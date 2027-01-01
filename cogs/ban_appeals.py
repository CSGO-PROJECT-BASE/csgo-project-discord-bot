"""
Ban appeals from the website become staff tickets (added 11 December 2026).

HOW IT WORKS
  1. A banned player signs in with Steam on example.com/appeal.html,
     sees their ban and says why it should be lifted. The website saves the
     appeal (table ban_appeals).
  2. Every minute this cog asks the website's internal database API for new
     appeals (POST /bot/rpc, listNewAppeals) and opens a ticket for each one:
     an "appeal-0042" channel in the ticket category that only staff can see.
     If the player's Discord is PROVEN linked to that Steam account (the
     launcher's Connect Discord button) and they are in the server, they are
     added to the ticket too, so staff can talk to them. A Discord name the
     player typed on the website is shown, but never trusted.
  3. Staff press Accept or Deny and type a message for the player. The
     player sees that message on the appeal page (decideAppeal). If they are
     in the server, they are also sent it in a DM.
  4. Accepting lifts the ban (16 Dec 2026; before that staff had to lift it
     in the admin launcher too). The bot asks the host (POST
     /v1/bot/appeal-lift, see host_api.py) to lift every active ban, with the
     appeal number, who accepted it and their message as the lift reason.
     The host_bans cog then lifts the Discord ban and tells the player by
     itself, as for any lift. If the host can't be reached, staff are told
     in the ticket to lift it in the admin launcher instead.
  5. Staff close the ticket with the usual Close Ticket button (no star
     rating: an appeal is not a support ticket). The transcript goes to the
     ticket log like any other ticket.

NEVER TWICE
  The ticket is noted in data.json ("ban_appeals" -> "opened") BEFORE the
  website is told about it, so if the website can't be reached at that moment
  the next check only retries telling it and does not open a second ticket.
  The Accept and Deny buttons and their form are read in on_interaction, so
  they still work after the bot restarts, and the website keeps the first
  answer if two staff answer at once.

WHAT IT NEEDS
  The same two .env lines as Supporter roles and reviews: DB_API_URL and
  SUPPORTER_API_TOKEN. The database needs sql/migrations/ban_appeals.sql run
  once ("Make the ban appeals table - run on the host VPS.bat").
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

import botlog
import host_api
from cogs import feedback, tickets
from cogs.host_bans import proven_discord_ids
from storage import data, save_data, is_moderator, send_log, is_proven_link

CHECK_EVERY_SECONDS = 60
CUSTOM_PREFIX = "csappeal:"
FORM_PREFIX = "csappeal:form:"
APPEAL_PAGE = "https://example.com/appeal.html"
# Say a problem with the database API at most this often in the staff channel.
PROBLEM_REPEAT_SECONDS = 6 * 3600

# "acceptall" (22 Dec 2026) is the second, clear press after staff were shown a
# ban newer than the appeal: it accepts and lifts that ban too.
ACTIONS = {"accept": "accepted", "deny": "denied", "acceptall": "accepted"}
OPEN_STATUSES = ("new", "open")   # the website's not-yet-decided statuses


class ApiError(Exception):
    pass


class OlderApi(ApiError):
    """The website's database API is older than the bot (it said "not_allowed")."""


def store() -> dict:
    section = data.setdefault("ban_appeals", {})
    # appeal id -> ticket channel id, for every appeal a ticket was opened for
    section.setdefault("opened", {})
    return section


def _clip(text, size: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= size else text[: size - 1] + "…"


async def call_api(method: str, *args):
    """One call to the website's database API (POST /bot/rpc)."""
    if not feedback.api_ready():
        raise ApiError("DB_API_URL and SUPPORTER_API_TOKEN are not in the bot's .env")
    try:
        async with feedback._http().post(
            f"{feedback.API_URL}/bot/rpc",
            json={"method": method, "args": list(args)},
            headers={"Authorization": f"Bearer {feedback.API_TOKEN}"},
        ) as response:
            try:
                body = await response.json(content_type=None)
            except Exception:  # noqa: BLE001
                body = None
            if response.status == 200:
                return (body or {}).get("result")
            reason = (body or {}).get("error") if isinstance(body, dict) else None
            if reason == "migration_needed":
                raise ApiError("the database needs sql/migrations/ban_appeals.sql run on it "
                               "(\"Make the ban appeals table - run on the host VPS.bat\")")
            if reason == "not_allowed":
                raise OlderApi("the database API on the VPS is older than the bot: put the new database API files in")
            if response.status == 401:
                raise ApiError("the database API refused the token (SUPPORTER_API_TOKEN must equal BOT_API_TOKEN)")
            raise ApiError(f"the database API answered {response.status} ({reason or 'no detail'})")
    except ApiError:
        raise
    except Exception as error:  # noqa: BLE001
        raise ApiError(f"could not reach the database API at {feedback.API_URL}: {error!r}")


def parse_button(custom_id: str):
    """'csappeal:accept:12' -> ('accept', 12); anything else -> None."""
    if not custom_id or not custom_id.startswith(CUSTOM_PREFIX) or custom_id.startswith(FORM_PREFIX):
        return None
    parts = custom_id[len(CUSTOM_PREFIX):].split(":")
    if len(parts) != 2 or parts[0] not in ACTIONS or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1])


def parse_form(custom_id: str):
    """'csappeal:form:deny:12' -> ('deny', 12); anything else -> None."""
    if not custom_id or not custom_id.startswith(FORM_PREFIX):
        return None
    parts = custom_id[len(FORM_PREFIX):].split(":")
    if len(parts) != 2 or parts[0] not in ACTIONS or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1])


def appeal_view(appeal_id: int, decided: bool = False) -> discord.ui.View:
    """Accept and Deny (greyed out once decided) and the usual Close Ticket
    button.

    17 Dec 2026: the Close Ticket button needs its own callback. A view sent
    with a message is remembered for THAT message, and discord.py looks there
    before the lasting TicketCloseView. A plain button does nothing when
    pressed, so Close Ticket on an appeal never answered ("This interaction
    failed") until the bot restarted. Now it opens the close form itself."""
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Accept", style=discord.ButtonStyle.success,
                                    custom_id=f"{CUSTOM_PREFIX}accept:{appeal_id}", disabled=decided))
    view.add_item(discord.ui.Button(label="Deny", style=discord.ButtonStyle.danger,
                                    custom_id=f"{CUSTOM_PREFIX}deny:{appeal_id}", disabled=decided))
    close = discord.ui.Button(label="Close Ticket", style=discord.ButtonStyle.secondary, emoji="🔒",
                              custom_id="close_ticket_button")

    async def close_pressed(interaction: discord.Interaction):
        await tickets.ask_to_close(interaction)

    close.callback = close_pressed
    view.add_item(close)
    return view


def _when(seconds) -> str:
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError):
        seconds = 0
    return f"<t:{seconds}:D>" if seconds > 0 else "unknown"


def _int_or_zero(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _sent_at(ticket: dict) -> int:
    """When the appeal was sent (unix seconds), from the ticket the bot saved.
    Tickets opened before 22 Dec 2026 only know when the ticket opened, a
    minute or so after the appeal: close enough to catch a newer ban."""
    try:
        sent = int(ticket.get("appeal_sent_at") or 0)
    except (TypeError, ValueError):
        sent = 0
    if sent > 0:
        return sent
    try:
        return int(datetime.fromisoformat(str(ticket.get("opened_at"))).timestamp())
    except (TypeError, ValueError):
        return 0


# What the player is told after an Accept (23 Dec 2026 review: never "Staff
# will lift your ban shortly" when a newer ban stays on). DMs are English, as
# the bot does not know a player's language; the appeal page says the same in
# the visitor's own language.
ACCEPTED_WORDS = {
    "lifted": "Your ban has been lifted.",
    "by_hand": "Staff will lift your ban by hand shortly.",
    "none": "You have no active ban any more, so there was nothing left to lift.",
    "newer_ban": ("But you have another ban from after you sent the appeal, so you are still banned. "
                  "That ban was not part of this appeal: if you think it is wrong, you can send a new appeal "
                  f"about it on {APPEAL_PAGE} once 7 days have passed (the page shows the date)."),
}


def _newer_ban_text(ban: dict) -> str:
    ends = "permanent" if not ban.get("expiresAt") else f"ends {_when(ban.get('expiresAt'))}"
    return (f"• {_clip(ban.get('reason') or 'no reason written', 200)} "
            f"(banned {_when(ban.get('createdAt'))}, {ends}, covers: {ban.get('scope') or 'all'})")


def bans_text(appeal: dict) -> str:
    bans = appeal.get("activeBans") or []
    if not bans:
        return ("No active ban any more: it was lifted or ran out after the appeal was sent. "
                f"The appeal was about: {_clip(appeal.get('banReason') or 'no reason written', 300)}")
    lines = []
    for ban in bans[:3]:
        ends = "permanent" if not ban.get("expiresAt") else f"ends {_when(ban.get('expiresAt'))}"
        lines.append(f"• {_clip(ban.get('reason') or 'no reason written', 200)} "
                     f"(banned {_when(ban.get('createdAt'))}, {ends}, covers: {ban.get('scope') or 'all'})")
    return "\n".join(lines)


def earlier_text(appeal: dict) -> str:
    before = appeal.get("earlierAppeals") or {}
    accepted, denied, other = (int(before.get(k) or 0) for k in ("accepted", "denied", "other"))
    if not (accepted or denied or other):
        return "None, this is their first"
    parts = []
    if denied:
        parts.append(f"{denied} turned down")
    if accepted:
        parts.append(f"{accepted} accepted")
    if other:
        parts.append(f"{other} still open")
    return ", ".join(parts)


# The card staff see for one ban appeal.
def appeal_embed(appeal: dict, number: int, member) -> discord.Embed:
    steam_id = str(appeal.get("steamId") or "")
    name = appeal.get("steamName") or "unknown name"
    embed = discord.Embed(
        title=f"Ban appeal #{number:04d}",
        description=(f"**{discord.utils.escape_markdown(_clip(name, 64))}** sent a ban appeal from the website "
                     f"{_when(appeal.get('createdAt'))}."),
        color=discord.Color.gold(),
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(name="Steam account",
                    value=f"[{steam_id}](https://steamcommunity.com/profiles/{steam_id})", inline=True)
    embed.add_field(name="Linked Discord (proven)",
                    value=member.mention if member is not None else "None in this server", inline=True)
    typed = _clip(appeal.get("discordName"), 40)
    embed.add_field(name="Discord name they typed",
                    value=(discord.utils.escape_markdown(typed) + " (not checked)") if typed else "None", inline=True)
    embed.add_field(name="Their ban now", value=_clip(bans_text(appeal), 1024), inline=False)
    answer = str(appeal.get("answer") or "").strip() or "-"
    # A long answer is split over two boxes rather than cut short.
    embed.add_field(name="Why the ban should be lifted", value=answer[:1024], inline=False)
    if len(answer) > 1024:
        embed.add_field(name="(continued)", value=_clip(answer[1024:], 1024), inline=False)
    extra = str(appeal.get("extra") or "").strip()
    if extra:
        embed.add_field(name="Anything else", value=_clip(extra, 1024), inline=False)
    embed.add_field(name="Earlier appeals", value=earlier_text(appeal), inline=False)
    embed.set_footer(text="Accept or Deny, then type a message for the player: they see it on the website. "
                          "Accepting lifts the ban by itself, with your message as the reason.")
    return embed


def appeal_guild(bot):
    """The server with our ticket category in it (the first server otherwise)."""
    category_id = data.get("config", {}).get("category_id") or 0
    for guild in bot.guilds:
        if category_id and guild.get_channel(category_id) is not None:
            return guild
    return bot.guilds[0] if bot.guilds else None


def linked_member(guild, steam_id: str):
    for discord_id in proven_discord_ids(str(steam_id or "")):
        member = guild.get_member(int(discord_id))
        if member is not None:
            return member
    return None


class DecisionModal(discord.ui.Modal):
    """What staff type when they press Accept or Deny. The sent form is read in
    BanAppeals.on_interaction, so it works even after a restart."""

    def __init__(self, action: str, appeal_id: int):
        accept = action in ("accept", "acceptall")
        # 22 Dec 2026: Accept lifts EVERY active ban the player has. The title
        # and the hint say so on every Accept, because a host older than this
        # bot cannot check for a ban newer than the appeal.
        title = {"accept": "Accept appeal: lifts every ban",
                 "acceptall": "Accept and lift the newer ban too"}.get(action, "Deny appeal")
        super().__init__(title=title, custom_id=f"{FORM_PREFIX}{action}:{appeal_id}")
        self.reply = discord.ui.TextInput(
            label="Message to the player (shown on the website)",
            placeholder=("Accept lifts every ban they have. Check their bans in the admin launcher first."
                         if accept else "For example: The demo from 3 December shows a wallhack."),
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=3,
            max_length=1000,
            custom_id="reply",
        )
        self.add_item(self.reply)

    async def on_submit(self, interaction: discord.Interaction):
        return  # handled in BanAppeals.on_interaction


# The part that turns ban appeals from the website into tickets.
class BanAppeals(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.last_problem = ""
        self.last_problem_said = 0.0

    async def cog_load(self):
        if feedback.api_ready():
            self.poll.start()
        else:
            botlog.event("Ban appeals: DB_API_URL and SUPPORTER_API_TOKEN are not in .env, so appeals are off.")

    async def cog_unload(self):
        self.poll.cancel()

    # ------------------------------------------------------------------
    # Opening tickets
    # ------------------------------------------------------------------

    async def _problem(self, guild, problem: str) -> None:
        """Log every problem; tell staff once, and again only if it lasts hours."""
        botlog.event(f"Ban appeals: {problem}")
        now = time.time()
        if problem == self.last_problem and now - self.last_problem_said < PROBLEM_REPEAT_SECONDS:
            return
        self.last_problem = problem
        self.last_problem_said = now
        channel = feedback.find_staff_channel(guild) if guild is not None else None
        if channel is not None:
            try:
                await channel.send(f"⚠️ Ban appeals from the website can't come through: {problem}.",
                                   allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as error:
                botlog.swallowed("ban appeals: telling staff about a problem", error)

    @tasks.loop(seconds=CHECK_EVERY_SECONDS)
    async def poll(self):
        try:
            await self.check_once()
        except Exception as error:  # noqa: BLE001 - an error escaping a loop stops it for good
            botlog.problem("Ban appeals: one check failed; trying again next time", error)

    @poll.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    async def check_once(self) -> list:
        """Open a ticket for every new appeal. Returns the appeal ids dealt with (for tests)."""
        guild = appeal_guild(self.bot)
        if guild is None:
            return []
        try:
            appeals = await call_api("listNewAppeals", 10)
        except ApiError as error:
            await self._problem(guild, str(error))
            return []
        if self.last_problem:
            botlog.event("Ban appeals: the database API answers again")
            self.last_problem = ""
        done = []
        for appeal in appeals or []:
            if not isinstance(appeal, dict) or not str(appeal.get("id", "")).isdigit():
                continue
            if await self.open_one(guild, appeal):
                done.append(int(appeal["id"]))
        return done

    # Opens the ticket for one appeal and remembers it, so it is never opened
    # twice.
    async def open_one(self, guild, appeal: dict) -> bool:
        appeal_id = int(appeal["id"])
        key = str(appeal_id)
        opened = store()["opened"]
        channel_id = opened.get(key)
        channel = guild.get_channel(int(channel_id)) if channel_id else None
        if channel is None:
            channel = await self._make_ticket(guild, appeal)
            if channel is None:
                return False
            opened[key] = channel.id
            save_data(data)
        try:
            await call_api("markAppealTicket", appeal_id, str(channel.id))
        except ApiError as error:
            # The ticket is open and noted: the next check only retries this.
            botlog.event(f"Ban appeals: ticket {channel.name} is open but the website was not told yet: {error}")
            return False
        return True

    # Makes the private channel for one appeal.
    async def _make_ticket(self, guild, appeal: dict):
        steam_id = str(appeal.get("steamId") or "")
        member = linked_member(guild, steam_id)
        staff_role_id = data["config"].get("staff_role_id")
        staff_role = guild.get_role(staff_role_id) if staff_role_id else None

        allow = dict(view_channel=True, send_messages=True, read_message_history=True,
                     attach_files=True, embed_links=True)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(manage_channels=True, **allow),
        }
        if staff_role is not None:
            overwrites[staff_role] = discord.PermissionOverwrite(**allow)
        if member is not None:
            overwrites[member] = discord.PermissionOverwrite(**allow)

        data["ticket_count"] = data.get("ticket_count", 0) + 1
        number = data["ticket_count"]
        name = f"appeal-{number:04d}"
        category = await tickets._category_with_room(guild)
        channel = None
        for place in ([category, None] if category is not None else [None]):
            try:
                channel = await guild.create_text_channel(
                    name=name, category=place, overwrites=overwrites,
                    reason=f"Ban appeal from the website (Steam {steam_id})")
                break
            except discord.Forbidden as error:
                botlog.problem(f"Ban appeals: not allowed to make {name}", error)
                break
            except discord.HTTPException as error:
                botlog.problem(f"Ban appeals: Discord refused to make {name}", error)
        if channel is None:
            data["ticket_count"] -= 1
            save_data(data)
            return None

        data["open_tickets"][str(channel.id)] = {
            "number": number,
            "user_id": member.id if member is not None else guild.me.id,
            "opened_at": datetime.now(timezone.utc).isoformat(),
            "kind": "appeal",
            # Never asks anyone for a star rating: an appeal is not support.
            "staff_ticket": True,
            "topic_name": "Ban appeal",
            "summary": str(appeal.get("answer") or "")[:1024],
            "appeal_id": int(appeal["id"]),
            "steam_id": steam_id,
            "appeal_sent_at": _int_or_zero(appeal.get("createdAt")),
        }
        save_data(data)

        mentions = []
        if staff_role is not None:
            mentions.append(staff_role.mention)
        if member is not None:
            mentions.append(member.mention)
        try:
            await channel.send(
                content=" ".join(mentions) or None,
                embed=appeal_embed(appeal, number, member),
                view=appeal_view(int(appeal["id"])),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=[member] if member is not None else False,
                    roles=[staff_role] if staff_role is not None else False),
            )
            if member is not None:
                await channel.send(
                    f"{member.mention}, staff will read your appeal here. You can add anything that helps, "
                    "like clips or screenshots. Their answer will also show on the appeal page on the website.",
                    allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.problem(f"Ban appeals: {name} was made but its first message could not be posted", error)

        log = discord.Embed(title="Ban Appeal Opened", color=discord.Color.gold(), timestamp=datetime.now(timezone.utc))
        log.add_field(name="Ticket", value=f"#{number:04d}", inline=True)
        log.add_field(name="Channel", value=channel.mention, inline=True)
        log.add_field(name="Steam", value=steam_id or "-", inline=True)
        await send_log(data["config"].get("ticket_log_channel_id"), guild, log)
        botlog.decision("ban appeals", f"opened {name} for appeal {appeal['id']} (Steam {steam_id}"
                        + (f", linked {botlog.who(member)})" if member is not None else ", no linked Discord in the server)"))
        return channel

    # ------------------------------------------------------------------
    # Accept and Deny
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        custom_id = (interaction.data or {}).get("custom_id", "")
        if interaction.type == discord.InteractionType.component:
            parsed = parse_button(custom_id)
            if parsed is None:
                return
            action, appeal_id = parsed
            if not is_moderator(interaction.guild, interaction.user):
                await interaction.response.send_message("Only staff can decide ban appeals.", ephemeral=True)
                return
            await interaction.response.send_modal(DecisionModal(action, appeal_id))
        elif interaction.type == discord.InteractionType.modal_submit:
            parsed = parse_form(custom_id)
            if parsed is None:
                return
            await self.decide(interaction, *parsed)

    # Staff press accept or refuse: saves it and tells the host. Nobody can
    # decide their own appeal.
    async def decide(self, interaction: discord.Interaction, action: str, appeal_id: int) -> None:
        if not is_moderator(interaction.guild, interaction.user):
            await interaction.response.send_message("Only staff can decide ban appeals.", ephemeral=True)
            return
        reply = str(tickets.form_answers(interaction.data or {}).get("reply") or "").strip()
        if len(reply) < 3:
            await interaction.response.send_message("Please type a message for the player.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        decision = ACTIONS[action]
        ticket = self._ticket_for(interaction, appeal_id)
        steam_id, sent_at = await self._appeal_facts(appeal_id, ticket)
        outcome, next_step = "", ""
        if decision == "accepted":
            # 23 Dec 2026 review: nobody accepts their own appeal, and an appeal
            # is only saved as accepted once the host has really lifted the ban
            # (or there was none). Every refusal leaves the appeal open.
            blocked = self._accept_blocked(interaction.user, steam_id)
            if blocked:
                botlog.decision("ban appeals", f"appeal {appeal_id}: Accept refused before asking the host")
                await interaction.followup.send(blocked, ephemeral=True)
                return
            if action == "accept" and await self._stopped_by_newer_ban(interaction, appeal_id, steam_id, sent_at):
                return
            status, problem = await self._status_now(appeal_id)
            if problem:
                await interaction.followup.send(
                    f"**Not accepted. Nothing was saved or lifted.** The website could not say whether this appeal "
                    f"is still open ({_clip(problem, 300)}). Try again in a minute.", ephemeral=True)
                return
            if status and status not in OPEN_STATUSES:
                await interaction.followup.send(
                    f"This appeal was already {status}, so nothing was lifted or changed.", ephemeral=True)
                await self._grey_out(interaction, appeal_id, None)
                return
            if action == "accept" and not sent_at:
                # 23 Dec 2026 review: without the date the newer ban check can't
                # run, and Accept lifts EVERY ban, so nothing is lifted by itself.
                outcome = "by_hand"
                botlog.decision("ban appeals", f"appeal {appeal_id}: no date for the appeal, nothing lifted by itself")
                next_step = ("\n\n**No ban was lifted by itself**: neither the ticket nor the website said when the "
                             "appeal was sent, so the bot could not check for a ban from after it. Check the player's "
                             "bans in the admin launcher, lift the right ones by hand with a reason, then close this "
                             "ticket.")
            else:
                outcome, next_step, view = await self._lift_ban(interaction.user, appeal_id, steam_id, reply,
                                                                 sent_at=sent_at, lift_newer=action == "acceptall")
                if outcome == "refused":
                    if view is not None:
                        await interaction.followup.send(next_step, ephemeral=True, view=view)
                    else:
                        await interaction.followup.send(next_step, ephemeral=True)
                    return
        try:
            result = await call_api("decideAppeal", appeal_id, {
                "decision": decision, "reply": reply, "staffName": interaction.user.display_name})
        except ApiError as error:
            if outcome == "lifted":
                await interaction.followup.send(
                    f"**The ban WAS lifted, but the appeal could not be saved** ({error}). Press Accept again in a "
                    "minute: the ban is already gone, so it only saves the answer.", ephemeral=True)
            else:
                await interaction.followup.send(f"Nothing was saved: {error}. Try again in a minute.", ephemeral=True)
            return
        result = result if isinstance(result, dict) else {}
        if not result.get("updated"):
            if outcome == "lifted":
                await interaction.followup.send(
                    f"**The ban was lifted**, but this appeal had just been {result.get('status') or 'answered'} by "
                    "someone else. Check the player's bans in the admin launcher.", ephemeral=True)
            else:
                await interaction.followup.send(
                    f"This appeal was already {result.get('status') or 'answered'}, so nothing changed.",
                    ephemeral=True)
            await self._grey_out(interaction, appeal_id, None)
            return

        word = "accepted" if decision == "accepted" else "turned down"
        await self._grey_out(interaction, appeal_id, f"{word.capitalize()} by {interaction.user.mention} · "
                                                     f"<t:{int(time.time())}:R>")
        steam_id = str(result.get("steamId") or "") or steam_id
        if decision != "accepted":
            next_step = "\n\nYou can close this ticket now."

        try:
            await interaction.channel.send(
                f"Appeal {word} by {interaction.user.mention}.\n**Message to the player:** {_clip(reply, 1500)}"
                + next_step, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("ban appeals: posting the decision in the ticket", error)
        told = await self._tell_player(interaction.guild, steam_id, decision, reply, outcome)
        await interaction.followup.send(
            f"Saved. The player sees your message on the appeal page"
            + (" and was sent it in a DM." if told else "."), ephemeral=True)
        botlog.decision("ban appeals", f"appeal {appeal_id} {decision} by {botlog.who(interaction.user)}")

    @staticmethod
    def _staff_steam(staff) -> str:
        """The Steam ID of the staff member pressing, from a PROVEN link only."""
        player = data.get("players", {}).get(str(getattr(staff, "id", "")))
        if isinstance(player, dict) and is_proven_link(player):
            return str(player.get("steam_id") or "")
        return ""

    def _accept_blocked(self, staff, steam_id: str) -> str:
        """Why this staff member may not accept now, or "" when they may.
        23 Dec 2026 review: nobody accepts their own appeal. When the bot can't
        tell who pressed or whose appeal it is, it can't rule that out, so the
        accept is not allowed (the new host refuses too, an older one cannot)."""
        staff_steam = self._staff_steam(staff)
        if not staff_steam:
            return ("**Not accepted. Nothing was saved; the appeal is still open.** Your Discord is not linked to your "
                    "Steam account, so the bot can't make sure this isn't your own appeal. Link it with Connect "
                    "Discord in the launcher and try again, or let another staff member decide.")
        if not steam_id:
            return ("**Not accepted. Nothing was saved; the appeal is still open.** Neither the ticket nor the website "
                    "said whose appeal this is, so the bot can't make sure it isn't yours. Try again in a minute; if "
                    "it stays like this, tell the owner: the appeal's record has no Steam account.")
        if staff_steam == str(steam_id):
            return ("**Not accepted. Nothing was saved; the appeal is still open.** This is your own appeal. Another "
                    "staff member must decide it.")
        return ""

    async def _status_now(self, appeal_id: int):
        """(status, problem). status is the appeal's status on the website
        ("new", "open", "accepted", "denied"), or "" when an older website
        can't say. Review 23 Dec 2026: any other failure (website down, 503)
        gives problem words, and then nothing may be lifted."""
        try:
            facts = await call_api("appealFacts", appeal_id)
        except OlderApi:
            return "", ""
        except ApiError as error:
            return "", str(error)
        return (str((facts or {}).get("status") or "") if isinstance(facts, dict) else ""), ""

    def _ticket_for(self, interaction, appeal_id: int) -> dict:
        """The open ticket saved for this appeal: its channel first, else any."""
        open_tickets = data.get("open_tickets", {})
        here = open_tickets.get(str(getattr(interaction.channel, "id", "")))
        if isinstance(here, dict) and here.get("appeal_id") == appeal_id:
            return here
        for ticket in open_tickets.values():
            if isinstance(ticket, dict) and ticket.get("appeal_id") == appeal_id:
                return ticket
        return {}

    async def _appeal_facts(self, appeal_id: int, ticket: dict):
        """(Steam ID, when the appeal was sent) for the newer ban check. From
        the saved ticket first; 23 Dec 2026 review: when that is missing (an old
        ticket, a lost data file) the website's own record is asked, so the
        check is never skipped just because the ticket was not saved."""
        steam_id = str(ticket.get("steam_id") or "")
        sent_at = _sent_at(ticket) if ticket else 0
        if steam_id and sent_at:
            return steam_id, sent_at
        try:
            facts = await call_api("appealFacts", appeal_id)
        except ApiError as error:
            botlog.decision("ban appeals", f"appeal {appeal_id}: the website could not say when it was sent: {error}")
            return steam_id, sent_at
        facts = facts if isinstance(facts, dict) else {}
        return (steam_id or str(facts.get("steamId") or ""),
                sent_at or _int_or_zero(facts.get("createdAt")))

    async def _stopped_by_newer_ban(self, interaction, appeal_id: int, steam_id: str, sent_at: int) -> bool:
        """22 Dec 2026 review: Accept lifts every active ban, so a ban given
        after the appeal was sent must never be lifted by surprise. Asks the
        host first; when there is a newer ban, nothing is saved and staff see
        that ban and a second, clear button. A host older than this bot cannot
        answer: then Accept carries on, and the form already told staff to
        check the player's bans in the admin launcher first."""
        if not steam_id or not sent_at:
            return False
        ok, answer, problem = await host_api.call("POST", "appeal-lift/check",
                                                  {"steamId": steam_id, "appealSentAt": sent_at})
        if not ok:
            botlog.decision("ban appeals", f"appeal {appeal_id}: newer ban check not possible: {problem}")
            return False
        newer = answer.get("newerBan")
        if not isinstance(newer, dict):
            return False
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Accept and lift the newer ban too", style=discord.ButtonStyle.danger,
                                        custom_id=f"{CUSTOM_PREFIX}acceptall:{appeal_id}"))
        await interaction.followup.send(
            "**Not accepted yet. Nothing was saved.** This player has a ban from **after** the appeal was sent:\n"
            + _newer_ban_text(newer)
            + "\n\nAccept lifts every ban the player has, this one too. Check it in the admin launcher. "
              "If it should be lifted as well, press the button below. If not, Deny the appeal or lift the "
              "old ban by hand in the admin launcher.", view=view, ephemeral=True)
        botlog.decision("ban appeals", f"appeal {appeal_id}: Accept stopped, a ban newer than the appeal is active")
        return True

    async def _lift_ban(self, staff, appeal_id: int, steam_id: str, reply: str, sent_at: int = 0,
                        lift_newer: bool = False):
        """Ask the host to lift every active ban on the player (16 Dec 2026),
        BEFORE anything is saved (23 Dec 2026 review). Returns (outcome, words,
        view). outcome "lifted" or "none" (no ban left): the appeal may be saved
        as accepted, words go in the ticket. outcome "refused": nothing may be
        saved, the appeal stays open, words (and a view, for a newer ban) go to
        the staff member alone. Sends when the appeal was sent, so a new host
        refuses to lift a newer ban unless staff pressed "Accept and lift the
        newer ban too"."""
        not_saved = "**Not accepted. Nothing was saved; the appeal is still open.** "
        if not steam_id:
            return "refused", not_saved + "The bot doesn't know whose appeal this is.", None
        ok, answer, problem = await host_api.call("POST", "appeal-lift", {
            "steamId": steam_id,
            "appealId": appeal_id,
            "staffName": str(getattr(staff, "display_name", "") or "staff")[:60],
            "staffSteamId": self._staff_steam(staff),
            "reply": _clip(reply, 200),
            "appealSentAt": sent_at,
            "liftNewer": lift_newer,
        })
        if not ok and answer.get("error") == "newer_ban":
            botlog.decision("ban appeals", f"appeal {appeal_id}: the host kept a ban newer than the appeal")
            newer = answer.get("newerBan") if isinstance(answer.get("newerBan"), dict) else {}
            view = discord.ui.View(timeout=None)
            view.add_item(discord.ui.Button(label="Accept and lift the newer ban too",
                                            style=discord.ButtonStyle.danger,
                                            custom_id=f"{CUSTOM_PREFIX}acceptall:{appeal_id}"))
            return "refused", (not_saved + "The host found a ban from **after** the appeal was sent:\n"
                               + _newer_ban_text(newer) + "\n\nCheck it in the admin launcher. If it should be "
                               "lifted as well, press the button below. If not, Deny the appeal or lift the old ban "
                               "by hand in the admin launcher."), view
        if not ok:
            botlog.decision("ban appeals", f"appeal {appeal_id}: the host did not lift the ban: {problem}")
            return "refused", (not_saved + f"The host did not lift the ban: {_clip(problem, 300)}\n"
                               "Try again in a minute, or let another staff member decide."), None
        if not answer.get("lifted"):
            return "none", ("\n\nThe player had no active ban any more, so there was nothing to lift. "
                            "You can close this ticket now."), None
        botlog.decision("ban appeals", f"appeal {appeal_id}: every ban on {steam_id} lifted by the host")
        return "lifted", ("\n\n**The ban has been lifted**, with the appeal and your message as the reason. The bot "
                          "lifts any Discord ban it made and tells the player by itself. You can close this ticket "
                          "now."), None

    async def _grey_out(self, interaction: discord.Interaction, appeal_id: int, status_line) -> None:
        message = interaction.message
        if message is None:
            return
        try:
            embed = message.embeds[0] if message.embeds else None
            if embed is not None and status_line:
                embed.add_field(name="Decision", value=status_line, inline=False)
                embed.set_footer(text="Staff have answered this appeal.")
            await message.edit(embed=embed, view=appeal_view(appeal_id, decided=True))
        except discord.HTTPException as error:
            botlog.swallowed("ban appeals: greying out the Accept and Deny buttons", error)

    async def _tell_player(self, guild, steam_id: str, decision: str, reply: str, outcome: str = "") -> bool:
        """DM the player if their proven Discord is in the server. Best effort."""
        if guild is None or not steam_id:
            return False
        member = linked_member(guild, steam_id)
        if member is None:
            return False
        if decision == "accepted":
            text = ("Your CS:GO Project ban appeal was **accepted**. "
                    + ACCEPTED_WORDS.get(outcome, ACCEPTED_WORDS["by_hand"]) + "\n"
                    + f"Message from staff: {_clip(reply, 1500)}")
        else:
            text = ("Your CS:GO Project ban appeal was **turned down**.\n"
                    f"Message from staff: {_clip(reply, 1500)}\n\nYou can see it any time on {APPEAL_PAGE}")
        try:
            await member.send(text)
            return True
        except discord.HTTPException as error:
            botlog.swallowed(f"ban appeals: DMing {botlog.who(member)} the answer (their DMs are closed)", error)
            return False


async def setup_cog(bot: commands.Bot):
    await bot.add_cog(BanAppeals(bot))
