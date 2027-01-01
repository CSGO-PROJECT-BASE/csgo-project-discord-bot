"""20 Dec 2026: an entry rule set to 0 is OFF, in every place."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from cogs import verification as V  # noqa: E402
from cogs import verify_common, verify_forms  # noqa: E402
from cogs import verify_sources as vs  # noqa: E402
from cogs.verify_commands import StaffCommands  # noqa: E402

OFF = vs.Thresholds(premier_min=0, min_hours=0, trust_review_at=75)


def person(**kw):
    """Nothing known about rank or hours, everything else clean."""
    ev = vs.Evidence(steam_id="76561198000000000", steam_name="Tester")
    ev.profile_public, ev.game_details_public, ev.hours = True, False, None
    ev.vac_bans, ev.game_bans = 0, 0
    for key, value in kw.items():
        setattr(ev, key, value)
    return ev


@pytest.fixture
def conf():
    c = verify_common.vconf()
    old = dict(c)
    yield c
    c.clear()
    c.update(old)


def test_nothing_about_rank_or_hours_stops_anyone_when_off():
    for ev in (person(), person(valve_friend_needed="76561198000000001"), person(premier_best=100, hours=0.0),
               person(faceit_best_level=1), person(season_medals={"3": 2}),
               person(fastcup_other_steam="76561198000000002", fastcup_url="x"),
               person(faceit_nickname="somebody")):
        ev.sources = {vs.VALVE_SOURCE: "error (timed out)", "FACEIT API": "not found"}
        decision = vs.decide(ev, OFF, typed_faceit="else")
        assert decision.outcome == "approve", (decision.deny, decision.fix, decision.review)


def test_the_other_checks_stay_when_rank_and_hours_are_off():
    def outcome(**kw):
        return vs.decide(person(**kw), OFF).outcome
    assert outcome(vac_bans=2) == "deny"
    assert outcome(vac_bans=1) == "review"
    assert outcome(vaclive_flags=1) == "deny"
    assert outcome(profile_public=False) == "fix"
    assert outcome(profile_public=None) == "review"
    assert outcome(other_platform_bans=["FACEIT: cheating"]) == "review"
    assert vs.decide(person(), OFF, duplicate_of="someone").outcome == "review"


def test_each_rule_is_separate():
    assert vs.decide(person(), vs.Thresholds(premier_min=0, min_hours=50)).outcome == "fix"
    with_hours = person(game_details_public=True, hours=10.0)
    assert vs.decide(with_hours, vs.Thresholds(premier_min=0, min_hours=50)).outcome == "deny"
    assert vs.decide(with_hours, vs.Thresholds(premier_min=4000, min_hours=0)).outcome == "review"


def test_rank_helper_is_not_asked_when_rank_is_off(monkeypatch):
    asked = []

    def fake(name):
        async def check(*args, **kwargs):
            asked.append(name)
        return check
    for name in [n for n in dir(vs) if n.startswith("check_")]:
        monkeypatch.setattr(vs, name, fake(name))
    asyncio.run(vs.gather_evidence("76561198000000000", OFF))
    assert "check_steam" in asked and "check_valve_gc" not in asked
    asked.clear()
    asyncio.run(vs.gather_evidence("76561198000000000", vs.Thresholds()))
    assert "check_valve_gc" in asked


def test_panel_form_and_friend_step_follow_the_settings(conf, monkeypatch):
    monkeypatch.setattr(vs, "RANK_HELPER_URL", "http://helper")

    async def fields():
        return len(verify_forms.ApplyModal(None).children)
    conf.update(premier_min=4000, min_hours=50)
    both = StaffCommands.requirement_lines()
    assert "Premier" in both and "50+ hours" in both and "game details" in both
    everything = asyncio.run(fields())
    assert V.friend_step(person(), "Now")
    conf.update(premier_min=0, min_hours=0)
    assert StaffCommands.requirement_lines() == "- A **public** Steam profile\n"
    assert asyncio.run(fields()) == everything - 2
    assert V.friend_step(person(), "Now") == ""


# ---- the owner's own setting, 20 Dec 2026: everything 0 except 50 hours --------

@pytest.fixture
def rank_0_trust_0_hours_50(conf):
    conf.update(premier_min=0, faceit_min_level=1, fastcup_min=0, esplay_min=1, trust_review_at=0.0,
                min_hours=50, review_unknown_trust=False, review_unknown_vaclive=False)
    return verify_common.thresholds()


def fifty(**kw):
    return person(**{"game_details_public": True, "hours": 50.0, **kw})


def test_rank_0_trust_0_hours_50_lets_people_in_whatever_is_known_about_rank(rank_0_trust_0_hours_50):
    for rank in ({}, {"premier_best": 10}, {"faceit_best_level": 1, "faceit_nickname": "other"},
                 {"season_medals": {"1": 1}}, {"valve_friend_needed": "76561198000000001"},
                 {"fastcup_other_steam": "76561198000000002", "fastcup_url": "x"}):
        for helper in ("ok", "not found", "error (timed out)", None):
            ev = fifty(**rank)
            ev.sources = {vs.VALVE_SOURCE: helper, vs.FASTCUP_SOURCE: "error"} if helper else {}
            decision = vs.decide(ev, rank_0_trust_0_hours_50, typed_faceit="typed")
            assert decision.outcome == "approve", decision.reasons()


def test_rank_0_trust_0_hours_50_still_wants_the_hours(rank_0_trust_0_hours_50):
    th = rank_0_trust_0_hours_50
    assert vs.decide(fifty(hours=49.0), th).outcome == "deny"
    assert vs.decide(fifty(hours=None, game_details_public=False), th).outcome == "fix"
    assert vs.decide(fifty(hours=None, game_details_public=None), th).outcome == "review"


def test_rank_0_trust_0_hours_50_keeps_the_cheater_checks(rank_0_trust_0_hours_50):
    def outcome(**kw):
        return vs.decide(fifty(**kw), rank_0_trust_0_hours_50).outcome
    assert rank_0_trust_0_hours_50.trust_review_at == 75
    assert outcome(trust=75.0) == "review" and outcome(trust=10.0) == "review" and outcome(trust=76.0) == "approve"
    assert outcome(trust=None) == "approve"
    assert outcome(vaclive_flags=1) == "deny" and outcome(vac_bans=2) == "deny" and outcome(game_bans=1) == "review"
    assert outcome(other_platform_bans=["FACEIT (cheating)"]) == "review"
    assert outcome(crossbans=[{"guild_name": "Somewhere", "reason": "cheating"}]) == "review"


def test_a_trust_line_staff_chose_is_kept(conf):
    conf.update(trust_review_at=40.0)
    assert verify_common.thresholds().trust_review_at == 40


def test_rank_0_trust_0_hours_50_says_nothing_about_rank(rank_0_trust_0_hours_50, monkeypatch):
    import json
    from cogs.verify_report import evidence_embed
    monkeypatch.setattr(vs, "RANK_HELPER_URL", "http://helper")
    words = ("premier", "faceit level", "fastcup", "esplay", "add our steam account", "rank helper")
    panel = StaffCommands.requirement_lines()
    assert "50+ hours" in panel and "game details" in panel
    ev = fifty(trust=10.0)   # held up by the cheater check only
    ev.sources = {"Steam": "ok", "FACEIT API": "not found"}
    decision = vs.decide(ev, rank_0_trust_0_hours_50)
    card = json.dumps(evidence_embed(ev, decision, {"steam": "x", "faceit": "", "found": "a", "hopes": "b"}, "t").to_dict())

    async def form():
        return " ".join(str(item.label) for item in verify_forms.ApplyModal(None).children)
    for text in (panel, V.friend_step(ev, "While you wait"), " ".join(decision.reasons()), asyncio.run(form()), card):
        assert not [word for word in words if word in text.lower()], text
    assert "rank rule is off" in card


def test_rank_0_trust_0_hours_50_never_waits_for_the_rank_helper(rank_0_trust_0_hours_50, monkeypatch):
    asked = []

    def fake(name):
        async def check(*args, **kwargs):
            asked.append(name)
        return check
    for name in [n for n in dir(vs) if n.startswith("check_")]:
        monkeypatch.setattr(vs, name, fake(name))
    asyncio.run(vs.gather_evidence("76561198000000000", rank_0_trust_0_hours_50, fastcup_id="1"))
    assert "check_valve_gc" not in asked and "check_fastcup" not in asked
    assert {"check_steam", "check_cstracker_api", "check_faceit_api"} <= set(asked)
