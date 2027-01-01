"""14 Nov 2026:
  - /cs mod unmute also ends an auto-mod spam mute (it only removed timeouts,
    so the member stayed muted in the channel they spammed)
  - launcher account unlock requests (cogs/identity_resets.py): a ticket for
    the player, a staff Reset token button, /cs mod resettoken
  - giveaways pay launcher balance and Stars automatically, and can repeat
Driven with the stand-in Discord server from test_creators_tickets_automod
and a made-up host, so no real Discord or host is needed."""
import asyncio
import os
import sys
import types
from datetime import datetime, timedelta, timezone

import discord
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import storage  # noqa: E402
import host_api  # noqa: E402
from cogs import moderation as M  # noqa: E402
from cogs import identity_resets as I  # noqa: E402
from cogs import giveaways as G  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_creators_tickets_automod import (  # noqa: E402,F401
    guild, run, make_automod, spam, Member,
)


class Response:
    def __init__(self, log):
        self.log = log
        self.deferred = False

    async def defer(self, **kw):
        self.deferred = True

    async def send_message(self, text=None, **kw):
        self.log.append(text)


class Followup:
    def __init__(self, log):
        self.log = log

    async def send(self, text=None, **kw):
        self.log.append(text)


def interaction(guild, user, message=None, channel=None):
    log = []
    return types.SimpleNamespace(guild=guild, user=user, response=Response(log), followup=Followup(log),
                                 message=message, channel=channel, said=log)


def admin(guild, name="mod"):
    m = guild.member(name)
    m.guild_permissions = discord.Permissions(administrator=True)
    m.top_role = 10
    return m


class FakeHost:
    """Stands in for host_api.call and records what was asked."""

    def __init__(self):
        self.calls = []
        self.answers = {}

    async def call(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        answer = self.answers.get(path)
        if callable(answer):
            return answer(payload)
        return answer or (True, {"ok": True}, "")


@pytest.fixture
def host(monkeypatch):
    fake = FakeHost()
    monkeypatch.setattr(host_api, "call", fake.call)
    monkeypatch.setattr(host_api, "configured", lambda: True)
    storage.data.pop(I.STORE_KEY, None)
    storage.data["giveaways"].clear()
    return fake


# ---------------------------------------------------------------- unmute

def test_mod_unmute_ends_the_spam_mute_in_that_channel(guild):
    cog, _ = make_automod(guild)
    general = guild.mk("general")
    m = guild.member("spammer")
    m.top_role = 1
    m.is_timed_out = lambda: False
    spam(cog, m, general)
    assert general.overwrites[m].send_messages is False

    mod = admin(guild)
    it = interaction(guild, mod)
    run(M.Moderation.unmute.callback(M.Moderation(None), it, m, "sorted", False))
    assert m not in general.overwrites
    assert storage.data["automod"]["spam_mutes"] == []
    assert "send messages again" in it.said[-1] and general.mention in it.said[-1]


def test_mod_unmute_removes_a_timeout_and_leaves_staff_blocks_alone(guild):
    m = guild.member("talker")
    m.top_role = 1
    timeouts = []
    m.is_timed_out = lambda: True

    async def timeout(until, reason=None):
        timeouts.append(until)
    m.timeout = timeout
    quiet = guild.mk("quiet")
    quiet.overwrites[m] = discord.PermissionOverwrite(send_messages=False)  # a staff member's own block
    it = interaction(guild, admin(guild))
    run(M.Moderation.unmute.callback(M.Moderation(None), it, m, "sorted", False))
    assert timeouts == [None]
    assert quiet.overwrites[m].send_messages is False
    assert "timeout is removed" in it.said[-1] and "everything: True" in it.said[-1]

    it = interaction(guild, admin(guild, "mod2"))
    m.is_timed_out = lambda: False
    run(M.Moderation.unmute.callback(M.Moderation(None), it, m, "sorted", True))
    assert m not in quiet.overwrites


def test_mod_unmute_of_someone_not_muted(guild):
    m = guild.member("fine")
    m.top_role = 1
    m.is_timed_out = lambda: False
    it = interaction(guild, admin(guild))
    run(M.Moderation.unmute.callback(M.Moderation(None), it, m, "x", False))
    assert "isn't muted" in it.said[-1]


# ---------------------------------------------------------------- unlock requests

STEAM = "76561198000000001"


def request(**over):
    ticket = {"id": "7", "steamId": STEAM, "createdAt": 1794000000, "steamName": "Steam A", "note": "new pc",
              "installId": "abc", "launcherVersion": "2.1.0", "pcName": "DESK", "hadLocalToken": False,
              "accountName": "Kiwi", "accountCreatedAt": 1790000000, "lastSeenAt": 1793000000,
              "discordId": "", "discordName": "", "installSeenWithAccount": 0, "installOtherAccounts": 0,
              "earlierResets": 0}
    ticket.update(over)
    return ticket


def unlock_cog(guild):
    bot = types.SimpleNamespace(get_guild=lambda i: guild, guilds=[guild], add_view=lambda v: None)
    return I.IdentityResets(bot)


def test_linked_player_gets_a_ticket_with_the_staff_buttons(guild, host):
    player = guild.member("owner")
    storage.data["players"][str(player.id)] = {"steam_id": STEAM, "steam_link_verified": True}
    host.answers["identity/feed"] = (True, {"ok": True, "tickets": [request()]}, "")
    cog = unlock_cog(guild)
    assert run(cog.check_once()) == 1
    ticket = next(c for c in guild.channels if c.name.startswith("unlock-"))
    assert player in ticket.overwrites
    first, control = ticket.sent[0], ticket.sent[-1]
    assert "Launcher account" in [f.name for f in first.embed.fields]
    assert isinstance(control.view, I.IdentityResetView)
    (record,) = storage.data[I.STORE_KEY].values()
    assert record["steam_id"] == STEAM and record["member_id"] == str(player.id)
    assert ("POST", "identity/posted", {"id": "7", "channelId": str(ticket.id)}) in host.calls


def test_unlinked_request_goes_to_the_staff_channel(guild, host, monkeypatch):
    staff = guild.mk("staff-notifications")
    from cogs import feedback
    monkeypatch.setattr(feedback, "find_staff_channel", lambda g: staff)
    host.answers["identity/feed"] = (True, {"ok": True, "tickets": [request()]}, "")
    assert run(unlock_cog(guild).check_once()) == 1
    assert "No Discord account is linked" in staff.sent[0].content
    assert isinstance(staff.sent[-1].view, I.IdentityResetView)
    assert not any(c.name.startswith("unlock-") for c in guild.channels)


def test_reset_button_is_staff_only_and_resets_once(guild, host):
    channel = guild.mk("unlock-0001")
    edits = []

    async def edit(**kw):
        edits.append(kw)
    message = types.SimpleNamespace(id=4242, edit=edit)
    storage.data.setdefault(I.STORE_KEY, {})["4242"] = {"id": "7", "steam_id": STEAM, "name": "Kiwi",
                                                        "member_id": "99", "channel_id": channel.id}
    host.answers["identity/reset"] = (True, {"ok": True, "name": "Kiwi", "hadToken": True}, "")
    view = I.IdentityResetView()

    nobody = guild.member("nobody")
    it = interaction(guild, nobody, message, channel)
    run(view.reset.callback(it))
    assert it.said == ["Only staff can do this."] and not host.calls

    mod = admin(guild)
    it = interaction(guild, mod, message, channel)
    run(view.reset.callback(it))
    method, path, payload = host.calls[-1]
    assert path == "identity/reset" and payload["steamId"] == STEAM and payload["id"] == "7"
    assert str(mod.id) in payload["by"]
    assert edits and edits[-1]["view"] is None
    assert "Try again" in channel.sent[-1].content and "<@99>" in channel.sent[-1].content

    it = interaction(guild, mod, message, channel)
    run(view.reset.callback(it))
    assert "already finished" in it.said[-1]
    assert len([c for c in host.calls if c[1] == "identity/reset"]) == 1


def test_resettoken_command(guild, host):
    host.answers["identity/reset"] = (True, {"ok": True, "name": "Kiwi", "hadToken": True}, "")
    mod = admin(guild)
    it = interaction(guild, mod)
    run(M.Moderation.resettoken.callback(M.Moderation(None), it, "new PC, checked Steam name", "123", None))
    assert "17-digit" in it.said[-1] and not host.calls

    it = interaction(guild, mod)
    run(M.Moderation.resettoken.callback(M.Moderation(None), it, "new PC, checked Steam name", STEAM, None))
    assert host.calls[-1][1] == "identity/reset" and "works again" in it.said[-1]

    typed = guild.member("typed")
    storage.data["players"][str(typed.id)] = {"steam_id": STEAM, "steam_link_verified": False}
    it = interaction(guild, mod)
    run(M.Moderation.resettoken.callback(M.Moderation(None), it, "x", None, typed))
    assert "hasn't linked" in it.said[-1]


# ---------------------------------------------------------------- giveaways

def giveaway_cog(guild):
    bot = types.SimpleNamespace(get_guild=lambda i: guild, guilds=[guild], add_view=lambda v: None)
    return G.Giveaways(bot)


def paid_giveaway(guild, channel, entrants, **over):
    record = {"prize": "", "channel_id": channel.id, "guild_id": guild.id, "host_id": 1, "winners": 1,
              "end_time": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
              "entrants": [m.id for m in entrants], "ended": False, "balance_cents": 500, "stars": 100,
              "repeat": False, "duration_seconds": 3600}
    record.update(over)
    storage.data["giveaways"]["111"] = record
    return record


def test_unlinked_member_cannot_enter_a_paid_giveaway(guild, host):
    channel = guild.mk("giveaways")
    paid_giveaway(guild, channel, [])
    storage.data["giveaways"]["111"]["end_time"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    m = guild.member("unlinked")
    message = types.SimpleNamespace(id=111)

    async def edit(**kw):
        pass
    message.edit = edit
    it = interaction(guild, m, message)
    run(G.GiveawayView().enter.callback(it))
    assert "Connect Discord" in it.said[-1] and storage.data["giveaways"]["111"]["entrants"] == []

    storage.data["players"][str(m.id)] = {"steam_id": STEAM, "steam_link_verified": True}
    it = interaction(guild, m, message)
    run(G.GiveawayView().enter.callback(it))
    assert storage.data["giveaways"]["111"]["entrants"] == [m.id]


def test_winner_is_paid_once_and_told(guild, host):
    channel = guild.mk("giveaways")
    winner = guild.member("winner")
    storage.data["players"][str(winner.id)] = {"steam_id": STEAM, "steam_link_verified": True}
    paid_giveaway(guild, channel, [winner])

    async def fetch_message(mid):
        async def edit(**kw):
            pass
        return types.SimpleNamespace(edit=edit)
    channel.fetch_message = fetch_message
    host.answers["payout"] = (True, {"ok": True, "steamId": STEAM}, "")
    cog = giveaway_cog(guild)
    assert run(cog._end_giveaway("111", guild)) == [winner.id]
    (call,) = [c for c in host.calls if c[1] == "payout"]
    assert call[2]["walletCents"] == 500 and call[2]["stars"] == 100 and call[2]["steamId"] == STEAM
    assert call[2]["ref"] == f"111-{winner.id}"
    assert "$5.00 launcher balance + 100 Stars" in channel.sent[-1].content
    assert "already in your launcher" in channel.sent[-1].content
    # a reroll never draws or pays the same winner again
    assert run(cog._end_giveaway("111", guild, reroll=True)) == []
    assert len([c for c in host.calls if c[1] == "payout"]) == 1


def test_failed_payout_is_tried_again(guild, host):
    channel = guild.mk("giveaways")
    winner = guild.member("winner")
    storage.data["players"][str(winner.id)] = {"steam_id": STEAM, "steam_link_verified": True}
    record = paid_giveaway(guild, channel, [winner])

    async def fetch_message(mid):
        async def edit(**kw):
            pass
        return types.SimpleNamespace(edit=edit)
    channel.fetch_message = fetch_message
    host.answers["payout"] = (False, {}, "Couldn't reach the host just now.")
    cog = giveaway_cog(guild)
    run(cog._end_giveaway("111", guild))
    assert record["payouts"][str(winner.id)]["state"] == "failed"
    assert "keep trying" in channel.sent[-1].content
    host.answers["payout"] = (True, {"ok": True, "steamId": STEAM}, "")
    run(cog._retry_payouts("111", record))
    assert record["payouts"][str(winner.id)]["state"] == "paid"
    assert "now in your launcher" in channel.sent[-1].content


def test_repeating_giveaway_starts_again(guild, host, monkeypatch):
    channel = guild.mk("giveaways")
    record = paid_giveaway(guild, channel, [], repeat=True)

    async def fetch_message(mid):
        async def edit(**kw):
            pass
        return types.SimpleNamespace(edit=edit)
    channel.fetch_message = fetch_message
    from cogs import set_roles
    monkeypatch.setattr(set_roles, "ping_for", lambda g, k: None)
    monkeypatch.setattr(set_roles, "allowed", lambda g, k: discord.AllowedMentions.none())
    run(giveaway_cog(guild)._end_giveaway("111", guild))
    new_id = record["repeated_as"]
    fresh = storage.data["giveaways"][new_id]
    assert fresh["repeat"] and not fresh["ended"] and fresh["balance_cents"] == 500 and fresh["stars"] == 100
    assert fresh["duration_seconds"] == 3600
