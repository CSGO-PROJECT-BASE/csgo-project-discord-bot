"""24 Dec 2026: the morning check and the warnings (cogs/status_watch.py, cogs/status_rules.py)."""
import asyncio
import datetime
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord  # noqa: E402
import pytest  # noqa: E402

import host_api  # noqa: E402
import storage  # noqa: E402
from cogs import status_rules as R  # noqa: E402
from cogs import status_watch as W  # noqa: E402

GB = R.GB
SERVERS = [f"10.0.0.1:{27015 + i}" for i in range(8)]


def at(day, hour, minute=0, month=12):
    return datetime.datetime(2026, month, day, hour, minute, tzinfo=datetime.timezone.utc).timestamp()


class Channel:
    def __init__(self):
        self.guild = types.SimpleNamespace(owner_id=77)
        self.sent, self.refuse = [], False

    async def send(self, text, allowed_mentions=None, silent=False):
        if self.refuse:
            raise discord.HTTPException(types.SimpleNamespace(status=503, reason="no"), "down")
        self.sent.append(types.SimpleNamespace(text=text, silent=silent, ping="<@" in text, allowed=allowed_mentions))


class World:
    def __init__(self, monkeypatch):
        storage.data.pop("status_watch", None)
        self.now = at(28, 12)
        self.channel = Channel()
        self.down, self.unknown = set(), set()
        self.disk = (True, "96 GB free on the VPS")
        self.cog = W.StatusWatch(types.SimpleNamespace(get_channel=lambda _id: self.channel))
        W._settings().update(channel_id=5, game_servers=list(SERVERS))
        monkeypatch.setattr(W, "save_data", lambda _d: None)
        monkeypatch.setattr(W.time, "time", lambda: self.now)
        monkeypatch.setattr(self.cog, "_http", lambda: None)

        async def checks(_session):
            keys = ["host", "database", "website", "website_data", "backup"] + [f"server {i}" for i in range(1, 9)]
            return {k: (None, "can't say yet") if k in self.unknown else (k not in self.down, "05:31, 4.2 GB") for k in keys}

        async def disk():
            return self.disk
        monkeypatch.setattr(W, "run_all_checks", checks)
        monkeypatch.setattr(W, "check_disk", disk)

    def minutes(self, n):
        for _ in range(n):
            asyncio.run(self.cog._watch_once())
            self.now += 60

    def morning(self):
        asyncio.run(self.cog._morning())

    @property
    def sent(self):
        return self.channel.sent


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def test_one_message_when_it_breaks_and_one_when_it_is_back(world):
    world.minutes(3)
    world.down = {"website"}
    world.minutes(2)
    assert world.sent == []
    world.minutes(20)
    assert len(world.sent) == 1 and world.sent[0].ping and "website" in world.sent[0].text
    world.down = set()
    world.minutes(1)
    assert len(world.sent) == 1                       # one good answer is not "back" yet
    world.minutes(10)
    assert len(world.sent) == 2 and "Back up" in world.sent[1].text and not world.sent[1].ping


def test_a_server_restart_says_nothing(world):
    world.down = {"server 4"}
    world.minutes(4)
    world.down = set()
    world.minutes(10)
    assert world.sent == []


def test_all_servers_down_is_one_message(world):
    world.down = {f"server {i}" for i in range(1, 9)}
    world.minutes(10)
    assert len(world.sent) == 1 and "None of the 8 game servers" in world.sent[0].text


def test_some_servers_down_share_a_line_and_show_no_address(world):
    world.down = {"server 1", "server 4", "server 6"}
    world.minutes(10)
    assert "servers 1, 4 and 6 don't answer" in world.sent[0].text and "10.0.0.1" not in world.sent[0].text


def test_night_is_silent_and_eight_o_clock_pings_once(world):
    world.now = at(28, 23)
    world.down = {"host"}
    world.minutes(10)
    assert len(world.sent) == 1 and world.sent[0].silent and not world.sent[0].ping
    world.now = at(29, 7, 58)
    world.minutes(2)
    assert len(world.sent) == 1
    world.minutes(30)
    assert len(world.sent) == 2 and world.sent[1].ping and not world.sent[1].silent
    assert "Still down since the night" in world.sent[1].text and "28 December 23:00" in world.sent[1].text


def test_broke_and_mended_in_the_night_is_only_a_line_at_nine(world):
    world.now = at(29, 2)
    world.down = {"website"}
    world.minutes(10)
    world.down = set()
    world.minutes(10)
    assert len(world.sent) == 2 and all(m.silent and not m.ping for m in world.sent)
    world.now = at(29, 8)
    world.minutes(3)
    assert len(world.sent) == 2
    world.now = at(29, 9)
    world.morning()
    assert "All well" in world.sent[2].text and "Broke and is fine again: the website, down from 02:00 to 02:11" in world.sent[2].text
    world.now = at(30, 9)
    world.morning()
    assert "Broke and" not in world.sent[3].text


def test_ping_hours_follow_uk_summer_time():
    assert R.uk_at(at(1, 7, 30, month=7)).hour == 8 and R.uk_at(at(1, 7, 30, month=12)).hour == 7
    assert [h for h in range(24) if R.ping_hours(h, 8, 22)] == list(range(8, 22))
    assert R.ping_hours(23, 20, 2) and R.ping_hours(1, 20, 2) and not R.ping_hours(2, 20, 2)


def test_discord_refusing_means_trying_again(world):
    world.down = {"host"}
    world.channel.refuse = True
    world.minutes(10)
    world.channel.refuse = False
    world.minutes(5)
    assert len(world.sent) == 1


def test_quiet_time_holds_messages_back(world):
    W._settings()["quiet_until"] = world.now + 600
    world.down = {"host", "server 2"}
    world.minutes(9)
    world.down = {"server 2"}                          # one good answer from the host when quiet ends
    world.minutes(20)
    assert len(world.sent) == 1 and "server 2" in world.sent[0].text and "host" not in world.sent[0].text


def test_one_good_answer_when_quiet_ends_is_not_told_as_down(world):
    W._settings()["quiet_until"] = world.now + 600
    world.down = {"host"}
    world.minutes(10)
    world.down = set()
    world.minutes(5)                                    # the first of these is the first good one, and quiet has ended
    assert world.sent == []


def test_the_bots_own_internet_drop_pings_nobody(world):
    world.down, world.channel.refuse = {"host", "website"} | {f"server {i}" for i in range(1, 9)}, True
    world.minutes(8)
    world.down, world.channel.refuse = set(), False
    world.minutes(5)
    assert world.sent == []


def restart(world, monkeypatch):
    world.cog = W.StatusWatch(types.SimpleNamespace(get_channel=lambda _id: world.channel))
    monkeypatch.setattr(world.cog, "_http", lambda: None)


def test_restart_with_an_untold_outage_that_is_over(world, monkeypatch):
    world.down, world.channel.refuse = {"host"}, True
    world.minutes(5)
    restart(world, monkeypatch)
    world.down, world.channel.refuse = set(), False
    world.minutes(5)
    assert world.sent == [] and W._settings()["outages"] == {}


def test_restart_in_a_told_outage_does_not_repeat_it(world, monkeypatch):
    world.down = {"host"}
    world.minutes(5)
    restart(world, monkeypatch)
    world.minutes(10)
    assert len(world.sent) == 1


def test_eight_o_clock_with_one_good_answer_pings_nobody(world):
    world.now = at(29, 7, 50)
    world.down = {"host"}
    world.minutes(10)
    world.down = set()
    world.minutes(5)
    assert len(world.sent) == 2 and not any(m.ping for m in world.sent) and "Back up" in world.sent[1].text


def test_eight_o_clock_leaves_out_what_cannot_be_checked(world):
    world.now = at(29, 6)
    world.down = {"database"}
    world.minutes(5)
    world.down, world.unknown = {"host"}, {"database"}
    world.minutes(5)
    world.now = at(29, 8)
    world.minutes(1)
    assert world.sent[-1].ping and "The host doesn't answer" in world.sent[-1].text and "database" not in world.sent[-1].text


def test_an_old_single_miss_is_not_the_beginning(world):
    world.down = {"website"}
    world.minutes(1)
    world.down, world.unknown = set(), {"website"}
    world.now += 6 * 3600
    world.minutes(1)
    world.down, world.unknown = {"website"}, set()
    world.cog._counters.clear()                         # the bot was restarted
    start = world.now
    world.minutes(5)
    assert f"Since {R.clock(start, start)}" in world.sent[0].text


def test_server_list_changed_while_the_message_is_on_its_way(world):
    # Both are told in one message when quiet time ends. Server 2 went down first,
    # so it is marked before the host: when it is gone, the host must still be marked.
    W._settings()["quiet_until"] = world.now + 7 * 60
    world.down = {"server 2"}
    world.minutes(1)
    world.down = {"server 2", "host"}
    send = world.channel.send

    async def send_and_change(*args, **kwargs):
        await send(*args, **kwargs)
        if len(world.sent) == 1:
            del W._settings()["outages"]["server 2"]
    world.channel.send = send_and_change
    world.minutes(15)
    assert "The host doesn't answer" in world.sent[0].text and "server 2" in world.sent[0].text
    assert sum("The host doesn't answer" in m.text for m in world.sent) == 1


def test_the_morning_names_only_servers_that_are_down_now(world):
    world.now = at(29, 8, 50)
    world.down = {"server 1", "server 2"}
    world.minutes(10)
    world.down = {"server 2"}
    world.morning()
    assert "Game server 2 doesn't answer. 7 of 8 do." in world.sent[-1].text


def test_morning_comes_once_and_says_all_well(world):
    world.now = at(29, 8, 55)
    world.morning()
    assert world.sent == []
    world.now = at(29, 9)
    world.morning()
    world.now += 300
    world.morning()
    assert len(world.sent) == 1 and "All well" in world.sent[0].text and "8 of 8" in world.sent[0].text


@pytest.mark.parametrize("missing", ["database", "backup", "website_data", "website", "server 3"])
def test_not_checked_is_never_all_well(world, missing):
    world.unknown = {missing}
    world.now = at(29, 9)
    world.morning()
    text = world.sent[0].text
    assert "All well" not in text and "Not checked" in text


def test_morning_goes_out_with_the_host_down_on_top(world):
    world.down, world.unknown = {"host"}, {"database", "backup", "website_data"}
    world.now = at(29, 8, 55)
    world.minutes(5)
    world.morning()
    lines = world.sent[-1].text.split("\n")
    assert "needs a look" in lines[0] and "host" in lines[1] and "Not checked" in world.sent[-1].text


def test_low_disk_is_said_in_the_morning(world):
    world.disk = (False, "12 GB free on the VPS")
    world.now = at(29, 9)
    world.morning()
    assert "needs a look" in world.sent[0].text and "12 GB" in world.sent[0].text


def test_the_hosts_answer_is_read_strictly():
    now = at(29, 9)
    good = {"database": {"ok": True}, "backup": {"looked": True, "newestAt": int(now - 3 * 3600), "sizeBytes": 4 * GB, "previousSizeBytes": 4 * GB}}
    assert [v[0] for v in R.read_health(good, now).values()] == [True, True]

    def backup(**changes):
        return R.read_health({"backup": {**good["backup"], **changes}}, now)["backup"][0]
    assert backup(newestAt=int(now - 27 * 3600)) is False
    assert backup(newestAt=None) is False
    assert backup(sizeBytes=GB) is False
    assert backup(previousSizeBytes=None) is True
    for odd in ({"looked": False}, {"newestAt": "today"}, {"newestAt": int(now + 9999)}, {"sizeBytes": True}):
        assert backup(**odd) is None
    for odd in ({}, {"database": 1}, {"database": {"ok": "yes"}}, {"database": {"ok": None}}):
        assert R.read_health(odd, now)["database"][0] is None


def test_with_the_host_down_nothing_else_is_asked(monkeypatch):
    storage.data.pop("status_watch", None)

    async def http(_session, url, want_ok_json):
        return (False, "no answer") if want_ok_json else (True, "answers")

    async def never(*_a, **_k):
        raise AssertionError("asked the host")
    monkeypatch.setattr(W, "check_http", http)
    monkeypatch.setattr(host_api, "has", never)
    out = asyncio.run(W.run_all_checks(None))
    assert out["host"][0] is False and {out[k][0] for k in ("database", "backup", "website_data")} == {None}


def test_only_administrators_change_it_and_staff_may_look():
    def allowed(command, admin):
        user = types.SimpleNamespace(guild_permissions=types.SimpleNamespace(administrator=admin))
        try:
            return asyncio.run(command.checks[0](types.SimpleNamespace(user=user, guild=None)))
        except W.app_commands.CheckFailure as error:
            return str(error)
    commands = {c.name: c for c in W.status_group.commands}
    assert set(commands) == {"now", "daily", "channel", "servers", "ping", "hours", "quiet", "test"}
    for name in set(commands) - {"now", "daily"}:
        assert allowed(commands[name], True) is True
        assert "/cs status now" in allowed(commands[name], False)
