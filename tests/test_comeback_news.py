"""Tests for the automatic news message and the slow, careful sending."""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("STATS_TOKEN", "tok")

import discord  # noqa: E402
import pytest  # noqa: E402
import storage  # noqa: E402
from cogs import comeback as C  # noqa: E402
from cogs import comeback_news as N  # noqa: E402

DAY = 86400
NOW = 1_800_000_000
FEED = {"items": [{"id": "january-2027", "title": "January Update", "date": "January 2027", "summary": "New things.",
                   "sections": ["Bots", "Maps"], "link": "https://example.com/news.html#january-2027"}]}


def test_feed_is_read_and_bad_answers_are_refused():
    item = N.newest_item(FEED)
    assert item == {"id": "january-2027", "title": "January Update", "month": 1798761600}
    for bad in (None, [], {}, {"items": []}, {"items": ["x"]}, {"items": [{"id": "a"}]}):
        assert N.newest_item(bad) is None
    assert N.month_start("soon") == 0


def say(days, best="three loadouts, 40 new music kits"):
    return N.text("Sam", N.newest_item(FEED), best, days, ("<t:1:t>", "<t:2:t>"))


def test_two_versions_by_time_away():
    short, long = say(21), say(43)
    assert say(42.9) == short and "a few weeks" in short and "Been a while" in long
    for words in (short, long):
        for part in ("Hiya Sam", "**January Update** is out. The best bits: three loadouts, 40 new music kits.",
                     "£500 ($625) of in-game money", "inish ", "ranked", "<t:1:t> to <t:2:t> your time",
                     '"Stop these messages"'):
            assert part in words, part
        assert "http" not in words and "New things" not in words and "Maps" not in words
    assert "best bits" not in say(21, "") and "best bits" not in say(60, "")


def test_stop_button_has_the_name_the_text_uses():
    async def labels():
        return [item.label for item in C.ComebackView(None, with_survey=False).children]
    assert asyncio.run(labels()) == ["Stop these messages"]


def test_name_and_reward_are_each_in_one_place(monkeypatch):
    monkeypatch.setattr(N, "SENDER", "")
    monkeypatch.setattr(N, "REWARD", "")
    for days in (21, 60):
        words = say(days)
        assert "the owner" not in words and "£" not in words and "money" not in words and "\n\n\n" not in words
        assert "CS:GO Project" in words and "we'll leave you be" in words


def test_best_bits_only_count_for_the_post_they_were_typed_for():
    item = N.newest_item(FEED)
    assert N.best_line({"news_best": {"id": "january-2027", "text": "x"}}, item) == "x"
    assert N.best_line({"news_best": {"id": "older", "text": "x"}}, item) == ""
    assert N.best_line({}, item) == ""
    assert N.clean_best(" a,  b\nc. ") == "a, b c" and len(N.clean_best("w" * 900)) <= 200


def test_busy_times_are_4pm_and_9pm_uk_summer_and_winter():
    import datetime
    for month, offset in ((1, 0), (7, 1)):
        now = datetime.datetime(2027, month, 15, 18, 5, 9, tzinfo=datetime.timezone.utc)
        uk = now + datetime.timedelta(hours=offset)
        four = int(datetime.datetime(2027, month, 15, 16 - offset, tzinfo=datetime.timezone.utc).timestamp())
        assert N.busy_times(now.timestamp(), uk) == (f"<t:{four}:t>", f"<t:{four + 5 * 3600}:t>")


def test_text_fits_discord():
    item = N.newest_item({"items": [{"id": "a", "title": "t" * 500}]})
    for days in (21, 60):
        assert len(N.text("n" * 300, item, N.clean_best("b" * 900), days, N.busy_times(NOW, C.uk_now()))) < 1900


def test_a_new_post_waits_and_gets_old():
    settings = {}
    first = N.remember(settings, {"id": "a", "month": NOW - 10 * DAY}, NOW)
    assert first["out"] == NOW - 10 * DAY and not N.is_current(first, NOW)
    assert N.is_current(first, NOW + DAY) and not N.is_current(first, NOW + 51 * DAY)
    assert N.remember(settings, {"id": "b", "month": NOW - 10 * DAY}, NOW + DAY)["out"] == NOW + DAY


def test_who_gets_the_news():
    def due(away, out=5, **extra):
        return bool(N.plan_news({"1": "s"}, {"s": NOW - away * DAY}, extra, NOW, "a", NOW - out * DAY))
    assert due(21) and due(180)
    assert not due(20) and not due(181)
    assert not due(30, out=40)                                    # they already played that update
    assert not due(30, opted_out=["1"])
    assert not due(30, last_sent={"1": NOW - 27 * DAY}) and due(30, last_sent={"1": NOW - 28 * DAY})
    assert not due(30, sent_for={"1": {"update": "a"}}) and due(30, sent_for={"1": {"update": "older"}})
    assert N.plan_news({"1": "s"}, {}, {}, NOW, "a", NOW) == []   # never played: not this message


class Member:
    bot = False

    def __init__(self, uid, sent, error=None, timeout=False):
        self.id, self.display_name, self.sent, self.error, self.timeout = uid, f"P{uid}", sent, error, timeout

    def is_timed_out(self):
        return self.timeout

    async def send(self, text, **kwargs):
        if self.error:
            raise self.error
        self.sent.append((self.id, text))


def refused(code):
    return discord.Forbidden(types.SimpleNamespace(status=403, reason="no"), {"code": code, "message": "no"})


@pytest.fixture
def world(monkeypatch):
    """Forty players away for 30 days, our server, and the News post above."""
    sent, pauses = [], []
    ids = [str(n) for n in range(1, 41)]
    monkeypatch.setitem(storage.data, "players", {
        u: {"steam_id": f"s{u}", "steam_name": f"P{u}", "steam_link_verified": True} for u in ids})
    monkeypatch.setitem(storage.data, "comeback", {C.SWITCH: True, "news_auto": True,
                                                  "news_seen": {"january-2027": {"at": NOW - 2 * DAY, "out": NOW - 2 * DAY}}})
    members = {int(u): Member(int(u), sent) for u in ids}
    guild = types.SimpleNamespace(get_member=members.get)
    cog = C.Comeback(types.SimpleNamespace(guilds=[guild], get_user=members.get))
    clock = types.SimpleNamespace(hour=18, minute=0, second=0, date=lambda: types.SimpleNamespace(isoformat=lambda: "2027-01-15"))
    state = types.SimpleNamespace(sent=sent, pauses=pauses, members=members, cog=cog, clock=clock,
                                  banned=set(), unknown=set(), left_at={}, item=N.newest_item(FEED))

    async def last_played(ids, accounts=None, not_banned=None, any_match=None):
        any_match.update({s: state.left_at.get(s, NOW - 30 * DAY) for s in ids})
        not_banned.update(s for s in ids if s not in state.banned | state.unknown)
        return {s: NOW - 30 * DAY for s in ids}

    async def fetch_news():
        return state.item

    async def pause():
        pauses.append(1)
    cog.fetch_last_played, cog.fetch_news, cog.pause = last_played, fetch_news, pause
    monkeypatch.setattr(C, "is_our_server", lambda g: g is guild)
    monkeypatch.setattr(C, "save_data", lambda d: None)
    monkeypatch.setattr(C, "uk_now", lambda: clock)
    monkeypatch.setattr(C.time, "time", lambda: NOW)
    return state


def test_at_most_25_a_day_with_a_pause_between_each(world):
    assert asyncio.run(world.cog.run_round()) == (25, 0)
    assert len(world.sent) == 25 and len(world.pauses) == 24
    assert asyncio.run(world.cog.run_round()) == (0, 0)           # same day, for example after a restart
    world.clock.date = lambda: types.SimpleNamespace(isoformat=lambda: "2027-01-16")
    assert asyncio.run(world.cog.run_round()) == (15, 0)
    assert len({uid for uid, _ in world.sent}) == 40              # nobody twice


def test_never_to_banned_opted_out_gone_timed_out_or_typed_links(world):
    world.banned = {"s1"}
    world.unknown = {"s2"}                                        # the host did not say
    C._settings()["opted_out"] = ["3"]
    del world.members[4]
    world.members[5].timeout = True
    storage.data["players"]["6"] = {"steam_id": "s6", "steam_link_verified": False}
    for uid in range(8, 41):
        del world.members[uid]
    assert asyncio.run(world.cog.run_round()) == (1, 0)
    assert [uid for uid, _ in world.sent] == [7]


def test_stops_when_discord_refuses_and_after_ten_closed_dms(world):
    world.members[1].error = refused(40003)
    assert asyncio.run(world.cog.run_round()) == (0, 1)
    assert asyncio.run(world.cog.run_round()) == (0, 0)
    C._settings().update(today=["", 0, 0], last_sent={}, sent_for={})
    for member in world.members.values():
        member.error = refused(C.CLOSED_DMS)
    assert asyncio.run(world.cog.run_round()) == (0, 10)


def test_switches_stop_it_at_once(world):
    async def off():
        C._settings()[C.SWITCH] = False
    world.cog.pause = off
    assert asyncio.run(world.cog.run_round()) == (1, 0)
    C._settings().update({C.SWITCH: True}, news_auto=False, today=["", 0, 0])
    assert asyncio.run(world.cog.run_round()) == (0, 0)
    C._settings()["news_auto"] = True
    world.clock.hour = C.LAST_HOUR_UK
    assert asyncio.run(world.cog.run_round()) == (0, 0)


def test_no_news_means_no_message_and_it_starts_off(world, monkeypatch):
    world.item = None
    assert asyncio.run(world.cog.run_round()) == (0, 0)
    monkeypatch.setitem(storage.data, "comeback", {})
    assert C._settings()[C.SWITCH] is False and C._settings()["news_auto"] is False


def test_a_match_they_left_last_week_means_no_message(world):
    """The reward counts the days from any match, so the message does too."""
    for uid in range(3, 41):
        del world.members[uid]
    world.left_at = {"s1": NOW - 5 * DAY}
    assert asyncio.run(world.cog.run_round()) == (1, 0)
    assert world.sent[0][0] == 2 and "a few weeks" in world.sent[0][1]


def test_long_away_players_get_the_long_away_text(world):
    world.left_at = {f"s{uid}": NOW - 60 * DAY for uid in range(1, 41)}
    asyncio.run(world.cog.run_round())
    assert all("Been a while" in text for _, text in world.sent)


def run_news_command(cog, text):
    said = []

    async def quiet(*args, **kwargs):
        said.extend(args)
    interaction = types.SimpleNamespace(
        response=types.SimpleNamespace(defer=quiet, send_message=quiet), followup=types.SimpleNamespace(send=quiet))
    asyncio.run(C.Comeback.news.callback(cog, interaction, text))
    return said[0]


def test_the_news_command_saves_the_best_bits_for_the_newest_post(world):
    settings = C._settings()
    assert "three loadouts, new maps" in run_news_command(world.cog, "Auto three loadouts, new maps.")
    assert settings["news_auto"] and settings["news_best"] == {"id": "january-2027", "text": "three loadouts, new maps"}
    asyncio.run(world.cog.run_round())
    assert "The best bits: three loadouts, new maps." in world.sent[0][1]
    saved = dict(settings["news_best"])
    assert "kept: three loadouts, new maps" in run_news_command(world.cog, "auto")
    assert settings["news_auto"] and settings["news_best"] == saved
    settings["news_best"]["id"] = "older"
    assert "older post" in run_news_command(world.cog, "auto")
    settings["news_best"]["id"] = saved["id"]
    world.item = None
    assert "not saved" in run_news_command(world.cog, "auto new maps") and settings["news_best"] == saved
    assert "kept" in run_news_command(world.cog, "auto") and settings["news_best"] == saved
    assert "cleared" in run_news_command(world.cog, "auto none") and settings["news_best"] == {}
    run_news_command(world.cog, "automatic doors are new")
    assert settings["news_auto"] is False and settings["news_text"] == "automatic doors are new"


def test_enable_says_it_starts_the_older_questions_too(world):
    said = []

    async def send(text, **kwargs):
        said.append(text)
    interaction = types.SimpleNamespace(response=types.SimpleNamespace(send_message=send))
    for on in (True, False):
        asyncio.run(C.Comeback.enable.callback(world.cog, interaction, on))
    assert "two older messages" in said[0] and "never finished a match" in said[0] and "two older" not in said[1]


def test_only_a_clear_no_counts_as_not_banned():
    rows = [{"steamId": "a", "banned": False, "lastMatchAt": 5, "lastAnyMatchAt": 9}, {"steamId": "b", "banned": True}, {"steamId": "c"}]

    class Answer:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self, content_type=None):
            return {"ok": True, "players": rows}
    cog = C.Comeback(bot=None)
    cog._http = lambda: types.SimpleNamespace(get=lambda *a, **k: Answer())
    clear = set()
    any_match = {}
    asyncio.run(cog.fetch_last_played(["a", "b", "c"], {}, clear, any_match))
    assert clear == {"a"} and any_match == {"a": 9}



def test_an_old_saved_switch_never_starts_messages_after_the_upload(world, monkeypatch):
    """22 Dec 2026: the live bot may have "enabled": true saved from before.
    The upload must not start messaging players by itself."""
    settings = C._settings()
    settings[C.SWITCH] = False
    settings["enabled"] = True
    assert asyncio.run(world.cog.run_round()) == (0, 0)
    assert settings["enabled"] is True          # left as it was, for the way back
