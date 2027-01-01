"""24 Dec 2026: GET /join-rules, the entry rules for the website (cogs/roster_api.py).

Same password as the staff list. It must follow /cs verify settings and say nothing
the verification panel does not already tell everyone.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import webapp  # noqa: E402
from cogs import roster_api as R  # noqa: E402
from cogs.verify_common import vconf  # noqa: E402

PASSWORD = "a-long-random-password-for-the-tests-only"


def ask(monkeypatch, config, headers=None):
    async def run():
        monkeypatch.setattr(webapp, "_app", web.Application())
        monkeypatch.setattr(R, "TOKEN", PASSWORD)
        await R.setup_cog(None)
        async with TestClient(TestServer(webapp.get_app())) as client:
            answer = await client.get("/join-rules", headers=headers if headers is not None
                                      else {"Authorization": f"Bearer {PASSWORD}"})
            return answer.status, await answer.json()

    for key, value in config.items():
        monkeypatch.setitem(vconf(), key, value)
    return asyncio.run(run())


RULES = {"premier_min": 6100, "faceit_min_level": 3, "fastcup_min": 820, "esplay_min": 1, "min_hours": 70.0, "reapply_hours": 24}


def test_the_rules_follow_the_settings_and_hold_nothing_else(monkeypatch):
    status, body = ask(monkeypatch, {**RULES, "trust_review_at": 61.0, "review_no_answer": True})
    assert status == 200
    # The whole answer: no cheater check limit, nothing about what goes to a moderator.
    assert body == {"rank": {"premier": 6100, "faceitLevel": 3, "fastcup": 820, "esplay": 1}, "hours": 70,
                    "reapplyHours": 24}
    assert ask(monkeypatch, {"premier_min": 9000})[1]["rank"]["premier"] == 9000


def test_a_rule_that_is_off_is_sent_as_off(monkeypatch):
    assert ask(monkeypatch, {**RULES, "premier_min": 0, "min_hours": 0})[1] == {
        "rank": None, "hours": None, "reapplyHours": 24}


def test_the_password_is_needed(monkeypatch):
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        status, body = ask(monkeypatch, RULES, headers)
        assert status == 401 and body == {"error": "unauthorized"}
