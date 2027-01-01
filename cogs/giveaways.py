# A part of the bot (cog). /cs giveaway start, stoprepeat, end, reroll, list.
# Pays Stars and balance, gives memberships.

import random
import re
from datetime import datetime, timezone, timedelta
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
import host_api
from cogs import giveaway_membership as membership_prize   # Supporter and Supporter+ (25 Dec 2026)
from storage import data, save_data, is_proven_link
from shared import cs, staff_check

giveaway_group = app_commands.Group(name="giveaway", description="Run giveaways", parent=cs)

DURATION_RE = re.compile(r"^(\d+)\s*([smhdw])$", re.IGNORECASE)
DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
# How long an ended giveaway is remembered (for /cs giveaway reroll), and how
# long the bot keeps trying to end one whose server it cannot find.
KEEP_ENDED_DAYS = 60
GIVE_UP_DAYS = 7

# AUTOMATIC PAYOUTS (14 Nov 2026). A giveaway can pay launcher balance and/or
# Stars straight into each winner's launcher account through the host
# (POST /v1/bot/payout, see host_api.py). Items are never paid this way: the
# owner's rule is that skins are not spawned for giveaways, so a skin prize is
# still typed into "prize" and handed out by staff as before.
#
# * Only members who linked their launcher account with Connect Discord can
#   enter a paid giveaway, because the bot has to know whose account to pay.
# * Each winner is paid once, whatever happens: the payout carries a
#   reference made of the giveaway and the winner, and the host refuses to
#   pay the same reference twice.
# * A payout the host could not make is tried again every 30 seconds, up to
#   PAY_TRIES times; after that staff are told in the staff channel.
MAX_BALANCE_DOLLARS = 1000
MAX_STARS = 100000
PAY_TRIES = 20

# REPEATING GIVEAWAYS (14 Nov 2026). With repeat on, the same giveaway starts
# again in the same channel as soon as one ends (same prize, payout, winners
# and length), so a daily or weekly giveaway runs by itself until a staff
# member turns it off with /cs giveaway stoprepeat.


def parse_duration(text: str):
    match = DURATION_RE.match(text.strip())
    if not match:
        return None
    amount, unit = match.groups()
    return timedelta(seconds=int(amount) * DURATION_UNITS[unit.lower()])


def balance_cents(giveaway: dict) -> int:
    try:
        return max(0, int(giveaway.get("balance_cents") or 0))
    except (TypeError, ValueError):
        return 0


def star_count(giveaway: dict) -> int:
    try:
        return max(0, int(giveaway.get("stars") or 0))
    except (TypeError, ValueError):
        return 0


def pays_out(giveaway: dict) -> bool:
    return balance_cents(giveaway) > 0 or star_count(giveaway) > 0


def payout_text(cents: int, stars: int) -> str:
    """'$5.00 launcher balance + 500 Stars'. The wallet is kept in US dollars;
    each player's launcher shows it in their own currency."""
    parts = []
    if cents > 0:
        parts.append(f"${cents / 100:,.2f} launcher balance")
    if stars > 0:
        parts.append(f"{stars:,} Stars")
    return " + ".join(parts)


def prize_line(giveaway: dict) -> str:
    """What the embed and the winner message call the prize."""
    prize = (giveaway.get("prize") or "").strip()
    paid = " + ".join(t for t in (payout_text(balance_cents(giveaway), star_count(giveaway)),
                                  membership_prize.prize_text(giveaway)) if t)
    if prize and paid and prize != paid:
        return f"{prize} ({paid})"
    return prize or paid or "a prize"


def linked_steam_id(user_id: int) -> str:
    """The Steam id this Discord member linked with the launcher's Connect
    Discord button, or "" (a typed-in link is never enough)."""
    player = data.get("players", {}).get(str(user_id))
    if is_proven_link(player):
        return str(player["steam_id"])
    return ""


# The card of a giveaway, open or ended.
def build_giveaway_embed(prize, host_id, winners, end_time, entrant_count, ended=False, giveaway=None):
    embed = discord.Embed(
        title=f"🎉 {'Giveaway Ended' if ended else 'Giveaway'}: {prize}",
        color=discord.Color.purple() if not ended else discord.Color.dark_grey(),
    )
    paid_note = ""
    if giveaway is not None and pays_out(giveaway):
        paid_note = ("\n\n💰 Paid straight into the winner's launcher account. To enter, connect your Discord "
                     "in the launcher first (Settings, Connect Discord).")
    if giveaway is not None and membership_prize.prize(giveaway) and not ended:
        paid_note = ("\n\n🎁 The membership goes straight to the winner's launcher account. To enter, connect your "
                     "Discord in the launcher first (Settings, Connect Discord).")
    repeat_note = "\n🔁 Starts again when it ends." if giveaway is not None and giveaway.get("repeat") and not ended else ""
    if not ended:
        embed.description = (
            f"Click 🎉 **Enter** below to join!\n\n"
            f"**Winners:** {winners}\n"
            f"**Ends:** <t:{int(end_time.timestamp())}:R>\n"
            f"**Hosted by:** <@{host_id}>\n"
            f"**Entries:** {entrant_count}"
            f"{repeat_note}{paid_note}"
        )
    else:
        embed.description = f"**Winners:** {winners}\n**Hosted by:** <@{host_id}>\n**Entries:** {entrant_count}"
    embed.set_footer(text=f"Ends at" if not ended else "Ended")
    embed.timestamp = end_time
    return embed


# Giveaway message ids whose entry count is being updated right now, and the
# ones that changed again while that update was on its way.
_count_updating: set = set()
_count_stale: set = set()


async def _refresh_entry_count(message: discord.Message) -> None:
    """Show the current number of entries on the giveaway message.

    When lots of people press Enter at once, Discord only allows a few edits
    of one message every few seconds, and every click used to queue its own
    edit behind the others. Now there is at most one edit on its way per
    giveaway; clicks that land meanwhile are covered by one more edit with the
    latest count when it finishes. The count shown at the end is the same.
    """
    message_id = message.id
    if message_id in _count_updating:
        _count_stale.add(message_id)
        return
    _count_updating.add(message_id)
    try:
        while True:
            _count_stale.discard(message_id)
            giveaway = data["giveaways"].get(str(message_id))
            if not giveaway or giveaway.get("ended"):
                return  # ending it draws the final embed
            end_time = datetime.fromisoformat(giveaway["end_time"])
            embed = build_giveaway_embed(
                prize_line(giveaway), giveaway["host_id"], giveaway["winners"], end_time,
                len(giveaway.get("entrants", [])), giveaway=giveaway,
            )
            try:
                await message.edit(embed=embed)
            except discord.HTTPException as error:
                botlog.swallowed("giveaways._refresh_entry_count", error)
            if message_id not in _count_stale:
                return
    finally:
        _count_updating.discard(message_id)
        _count_stale.discard(message_id)


class GiveawayView(discord.ui.View):
    """Persistent view: custom_id encodes nothing extra, we look the
    giveaway up by the message id the button is attached to."""

    def __init__(self):
        super().__init__(timeout=None)

    # A member presses Enter. A giveaway that pays into the launcher needs a
    # linked account.
    @discord.ui.button(label="Enter", emoji="🎉", style=discord.ButtonStyle.success, custom_id="giveaway_enter_button")
    async def enter(self, interaction: discord.Interaction, button: discord.ui.Button):
        giveaway = data["giveaways"].get(str(interaction.message.id))
        if not giveaway or giveaway.get("ended"):
            await interaction.response.send_message("This giveaway has ended.", ephemeral=True)
            return

        entrants = giveaway.setdefault("entrants", [])
        if interaction.user.id in entrants:
            entrants.remove(interaction.user.id)
            save_data(data)
            await interaction.response.send_message("You left the giveaway. Click again to re-enter.", ephemeral=True)
        else:
            # 14 Nov 2026: a paid giveaway needs to know whose launcher
            # account to pay, so only linked members can enter it.
            if (pays_out(giveaway) or membership_prize.prize(giveaway)) and not linked_steam_id(interaction.user.id):
                await interaction.response.send_message(
                    "This prize goes straight to your launcher account, so your Discord has to be connected "
                    "to it first. Open the launcher, go to Settings and press **Connect Discord**, then press "
                    "Enter again.", ephemeral=True)
                return
            entrants.append(interaction.user.id)
            save_data(data)
            await interaction.response.send_message("You're entered! Good luck 🍀", ephemeral=True)

        await _refresh_entry_count(interaction.message)


# The part for giveaways: starting, ending, drawing again and paying out.
class Giveaways(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(GiveawayView())
        self.check_giveaways.start()

    def cog_unload(self):
        self.check_giveaways.cancel()

    # ------------------------------------------------------------
    # Payouts
    # ------------------------------------------------------------

    async def _pay(self, message_id: str, giveaway: dict, winner_id: int) -> dict:
        """Pay one winner through the host. Returns their payout record:
        {"state": "paid" | "failed" | "not_linked", "tries": n, "problem": ".."}."""
        payouts = giveaway.setdefault("payouts", {})
        record = payouts.setdefault(str(winner_id), {"state": "waiting", "tries": 0})
        if record.get("state") in ("paid", "not_linked"):
            return record
        record["tries"] = int(record.get("tries") or 0) + 1
        payload = {
            "discordId": str(winner_id),
            "steamId": linked_steam_id(winner_id),
            "walletCents": balance_cents(giveaway),
            "stars": star_count(giveaway),
            # The same giveaway and winner always make the same reference, so
            # the host pays each winner once however often this is sent.
            "ref": f"{message_id}-{winner_id}"[:40],
            "note": f"Discord giveaway: {prize_line(giveaway)}"[:200],
        }
        ok, answer, problem = await host_api.call("POST", "payout", payload)
        if ok:
            record["state"] = "paid"
            record["steam_id"] = answer.get("steamId", "")
            record.pop("problem", None)
            botlog.decision("giveaways", f"giveaway {message_id}: paid {payout_text(payload['walletCents'], payload['stars'])} "
                                         f"to {winner_id} (Steam {record['steam_id']})")
        elif "not connected" in problem or "no launcher account" in problem:
            record["state"] = "not_linked"
            record["problem"] = problem
        else:
            record["state"] = "failed"
            record["problem"] = problem
        save_data(data)
        return record

    async def _tell_staff(self, guild, text: str) -> None:
        try:
            from cogs.feedback import find_staff_channel
            channel = find_staff_channel(guild)
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("giveaways: finding the staff notifications channel", error)
            channel = None
        if channel is None:
            botlog.warning("Giveaways: no staff notifications channel, so this was only logged: " + text)
            return
        try:
            await channel.send(text[:1900], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("giveaways: posting in the staff notifications channel", error)

    async def _retry_payouts(self, message_id: str, giveaway: dict) -> None:
        """Try again for winners the host could not pay yet."""
        for winner, record in list((giveaway.get("payouts") or {}).items()):
            if record.get("state") != "failed" or int(record.get("tries") or 0) >= PAY_TRIES:
                continue
            record = await self._pay(message_id, giveaway, int(winner))
            guild = self.bot.get_guild(giveaway["guild_id"])
            if guild is None:
                continue
            channel = guild.get_channel(giveaway["channel_id"])
            if record["state"] == "paid" and channel is not None:
                try:
                    await channel.send(f"<@{winner}> your **{prize_line(giveaway)}** is now in your launcher account.")
                except discord.HTTPException as error:
                    botlog.swallowed("giveaways: telling a winner a late payout went through", error)
            elif record["state"] == "failed" and int(record.get("tries") or 0) >= PAY_TRIES:
                await self._tell_staff(guild, f"Giveaway payout to <@{winner}> ({prize_line(giveaway)}) still failed "
                                              f"after {PAY_TRIES} tries: {record.get('problem')}. Please pay it by hand "
                                              "from the admin page.")

    # ------------------------------------------------------------
    # Ending
    # ------------------------------------------------------------

    async def _end_giveaway(self, message_id: str, guild: discord.Guild, reroll: bool = False):
        giveaway = data["giveaways"].get(message_id)
        if not giveaway:
            return None
        # 7 Oct 2026: a giveaway could be drawn twice, with two different sets
        # of winners announced. /cs giveaway end answers the staff member
        # first, and if the 30-second check ended the same giveaway in that
        # moment (or two staff ended it together) the draw ran again. A
        # giveaway that has already ended is now only ever drawn again by
        # /cs giveaway reroll.
        if not reroll and giveaway.get("ended"):
            return None
        gives_membership = membership_prize.prize(giveaway) is not None
        if gives_membership and (membership_prize.busy(message_id)
                                 or (reroll and membership_prize.unsettled(giveaway))):
            return None

        channel = guild.get_channel(giveaway["channel_id"])
        entrants = giveaway.get("entrants", [])
        winner_count = giveaway["winners"]

        # 7 Oct 2026: winners used to be drawn from everyone who ever pressed
        # Enter, so someone who had since left the server (or been banned)
        # could win. Only entrants who are still members are drawn from. If
        # the member list is not loaded (it always is in normal running), all
        # entrants are used, as before, rather than nobody.
        pool = list(entrants)
        if getattr(guild, "chunked", True):
            still_here = [user_id for user_id in pool if guild.get_member(user_id) is not None]
            if len(still_here) != len(pool):
                botlog.decision(
                    "giveaways",
                    f"giveaway {message_id}: {len(pool) - len(still_here)} entrant(s) have left the server "
                    "and were left out of the draw",
                )
            pool = still_here
        # 14 Nov 2026: a reroll never draws someone who was already paid.
        if reroll:
            already = {int(w) for w, r in (giveaway.get("payouts") or {}).items() if r.get("state") == "paid"}
            pool = [user_id for user_id in pool if user_id not in already]
        won_before = list(giveaway.get("members") or {})
        if gives_membership:
            pool = membership_prize.fair_pool(giveaway, pool)
        chosen = random.sample(pool, k=min(winner_count, len(pool))) if pool else []

        if gives_membership:
            membership_prize.note_winners(giveaway, chosen, won_before if reroll else None)
        if not reroll:
            giveaway["ended"] = True
            save_data(data)

        member_lines = []
        if gives_membership:
            member_lines = await membership_prize.give_all(message_id, giveaway, chosen)

        # Pay before announcing, so the message can say it is done.
        paid, unpaid = [], []
        if pays_out(giveaway):
            for winner in chosen:
                record = await self._pay(message_id, giveaway, winner)
                (paid if record["state"] == "paid" else unpaid).append((winner, record))

        if channel:
            prize = prize_line(giveaway)
            if chosen:
                mentions = ", ".join(f"<@{w}>" for w in chosen)
                result_text = f"🎉 Congratulations {mentions}! You won **{prize}**!"
                if pays_out(giveaway):
                    if paid:
                        result_text += "\n💰 " + ", ".join(f"<@{w}>" for w, _ in paid) + \
                                       ": it's already in your launcher account."
                    for winner, record in unpaid:
                        if record["state"] == "not_linked":
                            result_text += (f"\n<@{winner}>, your Discord isn't connected to a launcher account any "
                                            "more, so I couldn't pay you. Staff have been told.")
                        else:
                            result_text += (f"\n<@{winner}>, I couldn't pay you just now. I'll keep trying, and "
                                            "staff will step in if it still doesn't work.")
                result_text += "".join("\n" + line for line in member_lines)
            else:
                result_text = f"No valid entries — nobody won **{prize}**."

            try:
                await channel.send(result_text)
                if gives_membership:
                    membership_prize.mark_announced(giveaway, chosen)
            except discord.HTTPException as error:
                botlog.swallowed("giveaways._end_giveaway", error)

            if not reroll:
                try:
                    msg = await channel.fetch_message(int(message_id))
                    end_time = datetime.fromisoformat(giveaway["end_time"])
                    embed = build_giveaway_embed(
                        prize, giveaway["host_id"], winner_count, end_time, len(entrants), ended=True,
                        giveaway=giveaway,
                    )
                    await msg.edit(embed=embed, view=None)
                except (discord.NotFound, discord.HTTPException) as error:
                    botlog.swallowed("giveaways._end_giveaway", error)

        for winner, record in unpaid:
            if record["state"] == "not_linked":
                await self._tell_staff(guild, f"Giveaway winner <@{winner}> ({prize_line(giveaway)}) has no launcher "
                                              "account linked, so they could not be paid automatically. Please sort "
                                              "it out by hand or reroll.")

        if gives_membership:
            await membership_prize.after_announcing(self, guild, message_id, giveaway, chosen)

        if not reroll and giveaway.get("repeat"):
            await self._start_again(message_id, giveaway, guild)

        return chosen

    async def _start_again(self, message_id: str, old: dict, guild: discord.Guild) -> None:
        """A repeating giveaway: the same one again, in the same channel."""
        channel = guild.get_channel(old["channel_id"])
        seconds = int(old.get("duration_seconds") or 0)
        if channel is None or seconds <= 0:
            botlog.decision("giveaways", f"giveaway {message_id} was set to repeat but could not start again "
                                         "(its channel is gone or its length is unknown)")
            return
        record = await self._post_giveaway(
            channel, guild, host_id=old["host_id"], prize=old.get("prize", ""), winners=old["winners"],
            delta=timedelta(seconds=seconds), cents=balance_cents(old), stars=star_count(old), repeat=True)
        if record is not None:
            old["repeated_as"] = record
            save_data(data)

    async def _post_giveaway(self, channel, guild, *, host_id: int, prize: str, winners: int, delta: timedelta,
                             cents: int, stars: int, repeat: bool, membership: Optional[dict] = None):
        """Post a giveaway and remember it. Returns the new message id (text)."""
        end_time = datetime.now(timezone.utc) + delta
        record = {
            "prize": prize,
            "channel_id": channel.id,
            "guild_id": guild.id,
            "host_id": host_id,
            "winners": winners,
            "end_time": end_time.isoformat(),
            "entrants": [],
            "ended": False,
            "balance_cents": cents,
            "stars": stars,
            "repeat": repeat,
            "duration_seconds": int(delta.total_seconds()),
        }
        if membership:
            record["membership"] = membership
        embed = build_giveaway_embed(prize_line(record), host_id, winners, end_time, 0, giveaway=record)
        # 4 Oct 2026: members who picked Giveaways in the set-roles channel are
        # pinged. No role yet means no ping, and the giveaway posts as before.
        from cogs import set_roles
        ping = set_roles.ping_for(guild, "giveaways")
        message = await channel.send(
            content=ping or None, embed=embed, view=GiveawayView(),
            allowed_mentions=set_roles.allowed(guild, "giveaways"))
        data["giveaways"][str(message.id)] = record
        save_data(data)
        return str(message.id)

    @tasks.loop(seconds=30)
    async def check_giveaways(self):
        now = datetime.now(timezone.utc)
        for message_id, giveaway in list(data["giveaways"].items()):
            # One broken giveaway (a bad record, Discord refusing something)
            # must not stop the others ending, and an error escaping a
            # tasks.loop would stop it for good without a word.
            try:
                end_time = datetime.fromisoformat(giveaway["end_time"])
                if giveaway.get("ended"):
                    # 14 Nov 2026: payouts the host could not make yet.
                    if pays_out(giveaway):
                        await self._retry_payouts(message_id, giveaway)
                    if membership_prize.prize(giveaway):
                        await membership_prize.retry(self, message_id, giveaway)
                    # 7 Oct 2026: ended giveaways were kept for ever. They are
                    # forgotten KEEP_ENDED_DAYS after their end time, which
                    # leaves plenty of time for /cs giveaway reroll.
                    if now - end_time > timedelta(days=KEEP_ENDED_DAYS) and not membership_prize.still_needed(giveaway):
                        data["giveaways"].pop(message_id, None)
                        save_data(data)
                        botlog.decision("giveaways", f"forgot the old giveaway {message_id} ({giveaway.get('prize')})")
                    continue
                if now >= end_time:
                    guild = self.bot.get_guild(giveaway["guild_id"])
                    if guild:
                        await self._end_giveaway(message_id, guild)
                    elif now - end_time > timedelta(days=GIVE_UP_DAYS):
                        # 7 Oct 2026: when the server could not be found at the
                        # end time (Discord having a bad moment), the giveaway
                        # used to be marked ended there and then: no draw, no
                        # message, nobody won. It is now tried again every 30
                        # seconds, and only given up on after GIVE_UP_DAYS
                        # (the bot has really left that server).
                        giveaway["ended"] = True
                        save_data(data)
                        botlog.problem(f"Giveaway {message_id} was never drawn: its server could not be found "
                                       f"for {GIVE_UP_DAYS} days")
            except Exception as error:  # noqa: BLE001
                print(f"Giveaway {message_id} could not be ended: {error!r}")

    @check_giveaways.before_loop
    async def before_check_giveaways(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------

    @giveaway_group.command(name="start", description="Start a giveaway")
    @staff_check()
    @app_commands.describe(
        prize="Prize in words, if staff give it",
        duration="How long: 30m, 2h, 1d, 1w",
        balance="Balance for each winner, in US dollars",
        stars="Stars for each winner",
        repeat="Start again when it ends",
        membership="Membership for each winner",
        days="Membership days (30 if empty)",
    )
    async def start(
        self,
        interaction: discord.Interaction,
        duration: str,
        prize: str = "",
        winners: app_commands.Range[int, 1, 20] = 1,
        channel: discord.TextChannel = None,
        balance: app_commands.Range[float, 0, MAX_BALANCE_DOLLARS] = 0.0,
        stars: app_commands.Range[int, 0, MAX_STARS] = 0,
        repeat: bool = False,
        membership: Optional[Literal["Supporter+", "Supporter"]] = None,
        days: Optional[app_commands.Range[int, 1, membership_prize.MAX_DAYS]] = None,
    ):
        delta = parse_duration(duration)
        if delta is None:
            await interaction.response.send_message(
                "Invalid duration. Use a number plus s/m/h/d/w, e.g. `30m`, `2h`, `1d`.", ephemeral=True
            )
            return
        cents = int(round(float(balance) * 100))
        if membership or days:
            problem = ("Pick the `membership` those days are for." if not membership else
                       "A membership giveaway can't repeat by itself. Leave `repeat` off." if repeat else
                       f"A membership giveaway can have at most {membership_prize.MAX_WINNERS} winners."
                       if winners > membership_prize.MAX_WINNERS else
                       "Give a membership or `balance` and `stars`, not both in one giveaway. Start two."
                       if cents > 0 or stars > 0 else "")
            if problem:
                await interaction.response.send_message(problem, ephemeral=True)
                return
        if not prize.strip() and cents <= 0 and stars <= 0 and not membership:
            await interaction.response.send_message(
                "Say what the prize is: type it in `prize`, or give `balance` and/or `stars` to pay it "
                "automatically.", ephemeral=True)
            return
        if repeat and delta < timedelta(minutes=10):
            await interaction.response.send_message(
                "A repeating giveaway has to run for at least 10 minutes.", ephemeral=True)
            return
        if (cents > 0 or stars > 0) and not host_api.configured():
            await interaction.response.send_message(
                "I can't pay prizes automatically yet: " + host_api.NOT_SET_UP, ephemeral=True)
            return

        say = interaction.response.send_message
        gift = None
        if membership:
            # The database service is asked first, which can take longer than Discord waits.
            await interaction.response.defer(ephemeral=True)
            say = interaction.followup.send
            problem = await membership_prize.why_not_ready()
            if problem:
                await say(f"No giveaway started. I can't give memberships right now: {problem}.", ephemeral=True)
                return
            gift = {"role": membership_prize.ROLES[membership], "days": int(days or membership_prize.DEFAULT_DAYS)}

        target_channel = channel or interaction.channel
        await self._post_giveaway(
            target_channel, interaction.guild, host_id=interaction.user.id, prize=prize.strip(), winners=winners,
            delta=delta, cents=cents, stars=stars, repeat=repeat, membership=gift)
        botlog.decision("giveaways", f"{botlog.who(interaction.user)} started a giveaway in #{target_channel.name}: "
                                     f"{prize.strip() or '-'} / {payout_text(cents, stars) or 'no payout'}"
                                     f"{' / ' + membership_prize.prize_text({'membership': gift}) if gift else ''}"
                                     f"{' (repeats)' if repeat else ''}")

        extra = ""
        if cents > 0 or stars > 0:
            extra = f"\nEach winner gets **{payout_text(cents, stars)}** paid into their launcher account automatically."
        if gift:
            extra += (f"\nEach winner gets **{membership_prize.prize_text({'membership': gift})}** by itself when it "
                      "ends. Only members who connected their Discord in the launcher can enter.")
        if repeat:
            extra += "\nIt starts again each time it ends. Turn that off with `/cs giveaway stoprepeat`."
        await say(f"🎉 Giveaway started in {target_channel.mention}!{extra}", ephemeral=True)

    @giveaway_group.command(name="stoprepeat", description="Stop a repeat")
    @staff_check()
    async def stoprepeat(self, interaction: discord.Interaction, message_id: str):
        giveaway = data["giveaways"].get(message_id)
        if not giveaway:
            await interaction.response.send_message("No giveaway found with that message ID.", ephemeral=True)
            return
        # The one running now may be a later copy of the one named.
        while giveaway.get("repeated_as") and data["giveaways"].get(giveaway["repeated_as"]):
            message_id = giveaway["repeated_as"]
            giveaway = data["giveaways"][message_id]
        if not giveaway.get("repeat"):
            await interaction.response.send_message("That giveaway isn't set to repeat.", ephemeral=True)
            return
        giveaway["repeat"] = False
        save_data(data)
        botlog.decision("giveaways", f"{botlog.who(interaction.user)} stopped giveaway {message_id} repeating")
        await interaction.response.send_message(
            f"Giveaway `{message_id}` will finish as normal and won't start again.", ephemeral=True)

    @giveaway_group.command(name="end", description="End early")
    @staff_check()
    async def end(self, interaction: discord.Interaction, message_id: str):
        giveaway = data["giveaways"].get(message_id)
        if not giveaway:
            await interaction.response.send_message("No giveaway found with that message ID.", ephemeral=True)
            return
        if giveaway.get("ended"):
            await interaction.response.send_message("That giveaway has already ended.", ephemeral=True)
            return

        await interaction.response.send_message("Ending giveaway...", ephemeral=True)
        await self._end_giveaway(message_id, interaction.guild)

    # Command: draws a new winner for an ended giveaway.
    @giveaway_group.command(name="reroll", description="Pick new winners")
    @staff_check()
    async def reroll(self, interaction: discord.Interaction, message_id: str):
        giveaway = data["giveaways"].get(message_id)
        if not giveaway:
            await interaction.response.send_message("No giveaway found with that message ID.", ephemeral=True)
            return
        if not giveaway.get("ended"):
            await interaction.response.send_message("That giveaway hasn't ended yet.", ephemeral=True)
            return

        trying = membership_prize.unsettled(giveaway)
        if trying or membership_prize.busy(message_id):
            await interaction.response.send_message(
                "Not rerolled. I'm still trying to give the membership to " + (", ".join(f"<@{u}>" for u in trying) or
                "the winners") + ", and a reroll now could give one prize to two people. Try again once staff have "
                "read how it ended.", ephemeral=True)
            return
        note = ""
        if membership_prize.prize(giveaway):
            note = (" The new winner gets the membership too. Whoever already has it keeps it: a reroll takes nothing "
                    "back. I'll write in the staff channel who has what.")
        if pays_out(giveaway):
            note += " New winners are paid too. Anyone already paid keeps their prize and can't win again."
        await interaction.response.send_message("Rerolling..." + note, ephemeral=True)
        await self._end_giveaway(message_id, interaction.guild, reroll=True)

    @giveaway_group.command(name="list", description="List giveaways")
    @staff_check()
    async def list_giveaways(self, interaction: discord.Interaction):
        active = {mid: g for mid, g in data["giveaways"].items() if not g.get("ended") and g["guild_id"] == interaction.guild.id}
        if not active:
            await interaction.response.send_message("No active giveaways.", ephemeral=True)
            return

        lines = []
        for mid, g in active.items():
            end_time = datetime.fromisoformat(g["end_time"])
            flags = (" 💰" if pays_out(g) else "") + (" 🎁" if membership_prize.prize(g) else "") + (" 🔁" if g.get("repeat") else "")
            lines.append(f"**{prize_line(g)}**{flags} (ID `{mid}`) — ends <t:{int(end_time.timestamp())}:R>, "
                         f"{len(g.get('entrants', []))} entries")

        embed = discord.Embed(title="Active Giveaways", description="\n".join(lines), color=discord.Color.purple())
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = Giveaways(bot)
    await bot.add_cog(cog)
    for command in giveaway_group.walk_commands():
        command.binding = cog
