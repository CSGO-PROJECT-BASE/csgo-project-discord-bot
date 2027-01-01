"""10 Nov 2026: permanent launcher bans are banned on Discord too
(cogs/host_bans.py). Driven with a stand-in Discord server and made-up host
answers, so no real Discord or host is needed."""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord  # noqa: E402

import storage  # noqa: E402
from cogs import feedback  # noqa: E402
from cogs import host_bans as H  # noqa: E402

STAFF_ROLE_ID = 555000111
STAFF_ROLE = types.SimpleNamespace(id=STAFF_ROLE_ID)


class FakeMember:
    def __init__(self, member_id, staff=False, admin=False):
        self.id = member_id
        self.roles = [STAFF_ROLE] if staff else []
        self.guild_permissions = types.SimpleNamespace(administrator=admin)
        self.mention = f"<@{member_id}>"

    def __str__(self):
        return f"member{self.id}"


def _not_found():
    return discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "gone")


class FakeGuild:
    def __init__(self, members=(), already_banned=()):
        self.id = 9
        self.owner_id = 1
        self.members = {m.id: m for m in members}
        self.bans = set(already_banned)
        self.ban_calls = []
        self.unban_calls = []

    def get_member(self, member_id):
        return self.members.get(member_id)

    async def fetch_ban(self, user):
        if user.id not in self.bans:
            raise _not_found()
        return object()

    async def ban(self, user, reason=None, delete_message_seconds=0):
        self.ban_calls.append((user.id, reason))
        self.bans.add(user.id)

    async def unban(self, user, reason=None):
        if user.id not in self.bans:
            raise _not_found()
        self.unban_calls.append(user.id)
        self.bans.discard(user.id)


class FakeChannel:
    def __init__(self):
        self.sent = []

    async def send(self, text, allowed_mentions=None):
        self.sent.append(text)


def ban(steam_id, reason="Cheating", expires=0, scope="all", name="Cheater"):
    return {"banId": "5", "steamId": steam_id, "name": name, "reason": reason,
            "scope": scope, "createdAt": 1794000000, "expiresAt": expires}


def answer(*bans):
    return {"ok": True, "bans": list(bans)}


def setup(monkeypatch, guild):
    storage.data["players"].clear()
    storage.data.pop("host_bans", None)
    storage.data["players"]["100"] = {"steam_id": "765100", "steam_link_verified": True}   # proven
    storage.data["players"]["200"] = {"steam_id": "765200", "steam_link_verified": False}  # typed
    storage.data["players"]["300"] = {"steam_id": "765300", "discord_username": "old"}     # old launcher link
    storage.data["players"]["400"] = {"steam_id": "765400", "steam_link_verified": True}   # staff
    monkeypatch.setitem(storage.data.setdefault("config", {}), "staff_role_id", STAFF_ROLE_ID)
    monkeypatch.setattr(H, "save_data", lambda _data: None)
    channel = FakeChannel()
    monkeypatch.setattr(feedback, "find_staff_channel", lambda _guild: channel)
    cog = H.HostBans(types.SimpleNamespace(guilds=[guild]))
    return cog, channel


def run(cog, host_answer):
    return asyncio.run(cog.apply(host_answer))


def test_off_until_the_setting_is_filled_in():
    assert H.configured() is (bool(os.getenv("HOST_BANS_URL")))


def test_permanent_ban_with_proven_link_is_banned_once(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)])
    cog, channel = setup(monkeypatch, guild)
    done = run(cog, answer(ban("765100", reason="Aimbot")))
    assert done["banned"] == ["100"]
    assert guild.ban_calls[0][0] == 100 and "Aimbot" in guild.ban_calls[0][1]
    assert len(channel.sent) == 1 and "Cheater" in channel.sent[0] and "Aimbot" in channel.sent[0]
    # Never twice, also after a restart (the record lives in data.json).
    cog2 = H.HostBans(types.SimpleNamespace(guilds=[guild]))
    run(cog2, answer(ban("765100", reason="Aimbot")))
    run(cog, answer(ban("765100", reason="Aimbot")))
    assert len(guild.ban_calls) == 1 and len(channel.sent) == 1
    assert storage.data["host_bans"]["handled"]["9:100"]["ours"] is True


def test_player_not_in_the_server_is_still_banned(monkeypatch):
    guild = FakeGuild()
    cog, _ = setup(monkeypatch, guild)
    run(cog, answer(ban("765300")))   # old launcher link counts as proven
    assert [c[0] for c in guild.ban_calls] == [300]


def test_typed_links_timed_bans_and_matchmaking_only_bans_are_left_alone(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100), FakeMember(200)])
    cog, channel = setup(monkeypatch, guild)
    run(cog, answer(ban("765200"),                          # typed link
                    ban("765100", expires=1894000000),     # timed ban
                    ban("765300", scope="matchmaking")))   # matchmaking only
    assert guild.ban_calls == [] and channel.sent == []


def test_staff_are_never_banned_but_staff_are_told_once(monkeypatch):
    guild = FakeGuild(members=[FakeMember(400, staff=True)])
    cog, channel = setup(monkeypatch, guild)
    run(cog, answer(ban("765400")))
    run(cog, answer(ban("765400")))
    assert guild.ban_calls == []
    assert len(channel.sent) == 1 and "staff" in channel.sent[0]


def test_admin_is_never_banned(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100, admin=True)])
    cog, _ = setup(monkeypatch, guild)
    run(cog, answer(ban("765100")))
    assert guild.ban_calls == []


def test_lifting_the_launcher_ban_lifts_our_discord_ban_after_two_checks(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)])
    cog, channel = setup(monkeypatch, guild)
    run(cog, answer(ban("765100")))
    assert 100 in guild.bans
    run(cog, answer())                # missing once: nothing yet
    assert guild.unban_calls == []
    done = run(cog, answer())         # missing twice: unbanned
    assert done["unbanned"] == ["100"] and guild.unban_calls == [100]
    assert "9:100" not in storage.data["host_bans"]["handled"]
    assert "Unbanned" in channel.sent[-1]


def test_one_odd_answer_in_between_does_not_unban(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)])
    cog, _ = setup(monkeypatch, guild)
    run(cog, answer(ban("765100")))
    run(cog, answer())                # missing once
    run(cog, answer(ban("765100")))   # back: the count starts again
    run(cog, answer())                # missing once again
    assert guild.unban_calls == []


def test_bad_answers_change_nothing(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)])
    cog, _ = setup(monkeypatch, guild)
    run(cog, answer(ban("765100")))
    for bad in (None, {"ok": False}, {"ok": True}, {"ok": True, "bans": "x"}, []):
        run(cog, bad)
        run(cog, bad)
    assert guild.unban_calls == [] and 100 in guild.bans


def test_someone_already_banned_by_staff_is_never_unbanned_by_the_bot(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)], already_banned=[100])
    cog, channel = setup(monkeypatch, guild)
    run(cog, answer(ban("765100")))
    assert guild.ban_calls == [] and channel.sent == []
    run(cog, answer())
    run(cog, answer())
    assert guild.unban_calls == [] and 100 in guild.bans
    assert "9:100" not in storage.data["host_bans"]["handled"]


def test_staff_lifting_the_discord_ban_by_hand_is_respected(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)])
    cog, _ = setup(monkeypatch, guild)
    run(cog, answer(ban("765100")))
    guild.bans.discard(100)           # staff unbanned on Discord by hand
    run(cog, answer(ban("765100")))
    assert len(guild.ban_calls) == 1  # not banned again


def test_owner_and_moderator_roles_count_as_staff(monkeypatch):
    for role_id in (storage.OWNER_ROLE_ID, storage.MODERATOR_ROLE_ID):
        member = FakeMember(100)
        member.roles = [types.SimpleNamespace(id=role_id)]
        guild = FakeGuild(members=[member])
        cog, _ = setup(monkeypatch, guild)
        run(cog, answer(ban("765100")))
        assert guild.ban_calls == []


# 11 Nov 2026: the host's saved Discord id is a backup only.

def test_host_discord_id_is_used_when_the_bot_has_no_proven_link(monkeypatch):
    guild = FakeGuild()
    cog, _ = setup(monkeypatch, guild)
    host_ban = ban("765900")          # the bot knows nothing about this player
    host_ban["discordId"] = "900"
    done = run(cog, answer(host_ban))
    assert done["banned"] == ["900"] and [c[0] for c in guild.ban_calls] == [900]
    # Lifted on the host: our ban comes off after two checks, as always.
    run(cog, answer())
    run(cog, answer())
    assert guild.unban_calls == [900]


def test_bots_own_proven_link_wins_over_the_hosts_id(monkeypatch):
    guild = FakeGuild()
    cog, _ = setup(monkeypatch, guild)
    host_ban = ban("765100")
    host_ban["discordId"] = "999"
    run(cog, answer(host_ban))
    assert [c[0] for c in guild.ban_calls] == [100]


def test_typed_link_is_never_used_even_with_a_host_id(monkeypatch):
    guild = FakeGuild(members=[FakeMember(200)])
    cog, _ = setup(monkeypatch, guild)
    host_ban = ban("765200")          # bot only has a TYPED link (200) for it
    host_ban["discordId"] = "250"     # the host saved a proven one earlier
    run(cog, answer(host_ban))
    assert [c[0] for c in guild.ban_calls] == [250]   # never 200
    # And with no host id, the typed link alone still bans nobody.
    guild2 = FakeGuild(members=[FakeMember(200)])
    cog2, _ = setup(monkeypatch, guild2)
    run(cog2, answer(ban("765200")))
    assert guild2.ban_calls == []


def test_bad_host_discord_ids_are_ignored(monkeypatch):
    for bad in ("", "0", "abc", "12345678901234567890123", None, 5.5):
        guild = FakeGuild()
        cog, _ = setup(monkeypatch, guild)
        host_ban = ban("765900")
        host_ban["discordId"] = bad
        run(cog, answer(host_ban))
        assert guild.ban_calls == [], bad


# ---- 11 Dec 2026: lifted bans get a reason and the player is told ----------

class FakeUser:
    def __init__(self, user_id, closed=False):
        self.id = user_id
        self.closed = closed
        self.messages = []

    async def send(self, text):
        if self.closed:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "Cannot send messages to this user")
        self.messages.append(text)


def lifted(steam_id, reason="Cleared on appeal: the flag was wrong", at=None, ban_id="5", name="Cheater"):
    import time as _time
    return {"banId": ban_id, "steamId": steam_id, "name": name, "reason": "Cheating", "scope": "all",
            "liftedAt": int(at if at is not None else _time.time() + 5), "liftReason": reason}


def with_users(cog, users):
    async def fetch_user(user_id):
        return users[user_id]
    cog.bot.fetch_user = fetch_user


def test_lifted_ban_unbans_with_the_reason_and_tells_the_player(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)])
    cog, channel = setup(monkeypatch, guild)
    user = FakeUser(100)
    with_users(cog, {100: user})
    run(cog, answer(ban("765100")))
    reasons = []
    original = guild.unban

    async def unban(u, reason=None):
        reasons.append(reason)
        await original(u, reason=reason)
    guild.unban = unban
    both = {"ok": True, "bans": [], "lifted": [lifted("765100")]}
    run(cog, both)                      # missing once: nothing yet, and no message
    assert user.messages == []
    done = run(cog, both)               # unbanned, then told
    assert done["unbanned"] == ["100"] and done["told"] == ["100"]
    assert "Cleared on appeal" in reasons[0]
    assert "discord.gg/your-invite" in user.messages[0]
    assert "Cleared on appeal" not in user.messages[0]   # the reason is for staff
    assert any("Reason: Cleared on appeal" in s for s in channel.sent)
    run(cog, both)
    assert len(user.messages) == 1      # never twice


def test_player_still_banned_on_discord_by_staff_is_not_told(monkeypatch):
    guild = FakeGuild(members=[FakeMember(100)], already_banned=[100])
    cog, channel = setup(monkeypatch, guild)
    user = FakeUser(100)
    with_users(cog, {100: user})
    run(cog, answer(ban("765100")))
    both = {"ok": True, "bans": [], "lifted": [lifted("765100")]}
    for _ in range(3):
        run(cog, both)
    assert user.messages == [] and 100 in guild.bans


def test_message_that_cannot_be_delivered_is_reported_to_staff(monkeypatch):
    guild = FakeGuild(members=[])
    cog, channel = setup(monkeypatch, guild)
    with_users(cog, {100: FakeUser(100, closed=True)})
    done = run(cog, {"ok": True, "bans": [], "lifted": [lifted("765100")]})
    assert done["told"] == []
    assert any("Could not message" in s and "discord.gg/your-invite" in s for s in channel.sent)
    count = len(channel.sent)
    run(cog, {"ok": True, "bans": [], "lifted": [lifted("765100")]})
    assert len(channel.sent) == count   # said once


def test_bans_lifted_before_this_was_switched_on_are_not_messaged(monkeypatch):
    guild = FakeGuild(members=[])
    cog, channel = setup(monkeypatch, guild)
    user = FakeUser(100)
    with_users(cog, {100: user})
    import time as _time
    run(cog, {"ok": True, "bans": [], "lifted": [lifted("765100", at=_time.time() - 3600)]})
    assert user.messages == []


def test_typed_links_are_never_messaged(monkeypatch):
    guild = FakeGuild(members=[])
    cog, channel = setup(monkeypatch, guild)
    user = FakeUser(200)
    with_users(cog, {200: user})
    run(cog, {"ok": True, "bans": [], "lifted": [lifted("765200")]})
    assert user.messages == []


def test_banned_again_since_is_not_told(monkeypatch):
    guild = FakeGuild(members=[])
    cog, channel = setup(monkeypatch, guild)
    user = FakeUser(100)
    with_users(cog, {100: user})
    run(cog, {"ok": True, "bans": [ban("765100")], "lifted": [lifted("765100")]})
    assert user.messages == []
