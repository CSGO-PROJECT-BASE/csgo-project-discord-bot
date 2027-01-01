"""Tests for the come-back messages (cogs/comeback.py): who is asked what, the
buttons, and the answers going to the host's numbers."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("STATS_TOKEN", "tok")

import discord  # noqa: E402
import storage  # noqa: E402
from cogs import comeback as C  # noqa: E402

DAY = 86400
NOW = 1_800_000_000


def settings(**extra):
    base = {"opted_out": [], "last_sent": {}, "sent_for": {}, "news_text": ""}
    base.update(extra)
    return base


def test_players_who_played_are_asked_after_three_days():
    plan = C.plan_messages({"d1": "s1"}, {"s1": NOW - 4 * DAY}, settings(), NOW)
    assert plan == [("d1", "survey", NOW - 4 * DAY)]


def test_never_played_asked_once_when_account_is_old_enough_and_quiet():
    accounts = {"s1": (NOW - 5 * DAY, NOW - 4 * DAY)}
    assert C.plan_messages({"d1": "s1"}, {}, settings(), NOW, accounts) == [("d1", "never", 0)]
    # Already asked: not again.
    done = settings(sent_for={"d1": {"never": NOW - DAY}})
    assert C.plan_messages({"d1": "s1"}, {}, done, NOW + 8 * DAY, accounts) == []


def test_never_played_not_asked_too_soon_or_too_late_or_while_active():
    too_new = {"s1": (NOW - 2 * DAY, NOW - 2 * DAY)}
    too_old = {"s1": (NOW - 30 * DAY, NOW - 25 * DAY)}
    active = {"s1": (NOW - 6 * DAY, NOW - 3600)}
    for accounts in (too_new, too_old, active):
        assert C.plan_messages({"d1": "s1"}, {}, settings(), NOW, accounts) == []
    # Without account details (an older host) nobody gets the question.
    assert C.plan_messages({"d1": "s1"}, {}, settings(), NOW) == []


def test_buttons_fit_discord_limits():
    async def build():
        views = [C.ComebackView(None, with_survey=True), C.ComebackView(None, with_survey=True, asked="never"),
                 C.ComebackView(None, with_survey=False)]
        ids = set()
        for view in views:
            assert len(view.children) <= 25
            for item in view.children:
                assert len(item.label) <= 80
                ids.add(item.custom_id)
        # The first question keeps its old ids, so old messages still work.
        assert "cscomeback:crashed" in ids and "cscomeback:nogame" in ids
        assert "cscomeback:never:setup" in ids
        return views
    asyncio.run(build())


class FakeResponse:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, content_type=None):
        return {"ok": True}


class FakeSession:
    def __init__(self):
        self.posts = []

    def post(self, url, params=None, json=None):
        self.posts.append((url, params, json))
        return FakeResponse()


def test_answers_go_to_the_host_with_the_steam_id():
    storage.data.setdefault("players", {})["42"] = {"steam_id": "76561198000000003"}
    cog = C.Comeback(bot=None)
    fake = FakeSession()
    cog._http = lambda: fake
    entry = {"answer": "cheaters", "at": NOW, "asked": "survey"}
    ok = asyncio.run(cog.push_answer("42", entry))
    assert ok and entry["pushed"] is True
    url, params, body = fake.posts[0]
    assert url.endswith("/v1/stats/exit_reason") and params == {"token": C.STATS_TOKEN}
    assert body == {"steamId": "76561198000000003", "answer": "cheaters", "reason": "", "at": NOW, "asked": "survey"}


def test_unlinked_players_are_not_sent():
    cog = C.Comeback(bot=None)
    fake = FakeSession()
    cog._http = lambda: fake
    assert asyncio.run(cog.push_answer("nobody", {"answer": "time", "at": NOW})) is False
    assert fake.posts == []
