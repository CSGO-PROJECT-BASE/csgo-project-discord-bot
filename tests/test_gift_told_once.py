"""A winner of the bot's own membership giveaway is told once: by the giveaway
(cogs/giveaway_membership.py) and not by cogs/gift_messages.py as well."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_supporter_roles as S  # noqa: E402
from cogs import gift_messages as G, supporter_roles as SR  # noqa: E402

MID = "123456789012345678"


def giveaway(state, steam=None):
    return {MID: {"members": {"5": {"state": state, "steam": steam or S.WINNER}}}}


@pytest.mark.parametrize("state, own", [("waiting", True), ("held", True), ("given", True),
                                        ("refused", False), ("gave_up", False)])
def test_only_wins_the_giveaway_tells_itself_are_left_out(state, own):
    assert G.told_by_the_giveaway(f"giveaway-{MID}:{S.WINNER}", giveaway(state)) is own


def test_other_prizes_and_other_people_are_still_told():
    held = giveaway("given")
    assert not G.told_by_the_giveaway(f"cup5v5-6:{S.WINNER}", held)
    assert not G.told_by_the_giveaway(f"giveaway-christmas:{S.WINNER}", held)
    assert not G.told_by_the_giveaway(f"giveaway-{MID}:{S.WINNER}", giveaway("given", "76561198000009999"))
    assert not G.told_by_the_giveaway(f"giveaway-{MID}:{S.WINNER}", None)


@pytest.fixture
def own_giveaway(monkeypatch):
    # setitem puts the shared list back afterwards: other tests need it.
    monkeypatch.setitem(SR.data, "giveaways", giveaway("given"))


def test_the_bot_stays_quiet_about_its_own_giveaway_and_tells_the_cup(own_giveaway):
    cog, guild, api = S.make()
    winner = S.link(guild, 100, S.WINNER)
    cog.call = S.with_gifts(api)
    api.gifts = [S.gift(ref=f"giveaway-{MID}")]
    assert S.run(cog.tell_winners()) == 0 and winner.dms == []
    SR.data["giveaways"].clear()      # forgotten later: still not told again
    assert S.run(cog.tell_winners()) == 0 and winner.dms == []
    api.gifts.append(S.gift())
    assert S.run(cog.tell_winners()) == 1
    assert "2v2 cup" in winner.dms[0]


def test_no_thank_you_even_if_the_website_does_not_say_it_is_a_gift(own_giveaway):
    SR.data["giveaways"][MID]["members"] = {"100": {"state": "waiting", "steam": S.WINNER}}
    cog, guild, api = S.make()
    winner = S.link(guild, 100, S.WINNER)
    api.holders = [{"steamId": S.WINNER, "role": "supporter", "lifetime": False}]
    S.run(cog.sync_roles())
    assert [r.name for r in winner.roles] == ["Supporter+"] and winner.dms == []
