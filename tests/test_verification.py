"""Tests for cogs/verify_sources.py: the decision rules against the Rule 18
requirements. (4 Nov 2026: the cstracker.gg and csst.at page readers were
removed along with those sources, and their tests with them.) Run with:
python -m pytest tests -q"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cogs import verify_sources as vs  # noqa: E402


# ---- rules -------------------------------------------------------------------

TH = vs.Thresholds()


def clean(**kw):
    """A player who meets everything. Tests override one thing at a time."""
    ev = vs.Evidence(steam_id="76561198000000000", steam_name="Tester")
    ev.profile_public, ev.game_details_public, ev.hours = True, True, 900.0
    ev.vac_bans, ev.game_bans = 0, 0
    ev.offer_premier(12000, vs.VALVE_SOURCE)
    # Every Premier season checked by our rank helper, and FACEIT says this
    # Steam account has no FACEIT account, so a low rank can be denied.
    ev.sources = {"Steam": "ok", vs.VALVE_SOURCE: "ok", "FACEIT API": "not found", "Leetify API": "not found"}
    for k, v in kw.items():
        setattr(ev, k, v)
    return ev


def test_clean_player_approved():
    assert vs.decide(clean(), TH).outcome == "approve"


def test_rank_from_old_season_medal_counts():
    ev = clean(premier_best=3000, season_medals={"2": 3})   # blue medal = 10,000+ in season 2
    assert vs.decide(ev, TH).outcome == "approve"


def test_light_blue_medal_is_ambiguous_so_review():
    ev = clean(premier_best=3000, season_medals={"3": 2})
    d = vs.decide(ev, TH)
    assert d.outcome == "review" and "5,000 to 9,999" in d.review[0]


def test_faceit_level_4_alone_is_enough():
    ev = clean(premier_best=None, faceit_best_level=4, faceit_best_source="FACEIT API (cs2)")
    assert vs.decide(ev, TH).outcome == "approve"


def test_low_rank_everywhere_denied():
    ev = clean(premier_best=6000, season_medals={"4": 1})
    assert vs.decide(ev, TH).outcome == "deny"


def test_low_rank_but_seasons_unchecked_goes_to_review():
    ev = clean(premier_best=6000)
    ev.sources[vs.VALVE_SOURCE] = "error (timed out)"
    d = vs.decide(ev, TH)
    assert d.outcome == "review" and "rank helper" in d.review[0]


def test_low_rank_with_a_faceit_account_is_a_mods_call():
    # 4 Nov 2026: nothing we ask shows a best ever FACEIT level any more, so
    # a player with a FACEIT account below level 4 might have been higher.
    ev = clean(premier_best=6000, faceit_best_level=3, faceit_best_source="FACEIT API (cs2)")
    ev.sources["FACEIT API"] = "ok"
    d = vs.decide(ev, TH)
    assert d.outcome == "review" and "FACEIT level" in d.review[0]


def test_no_rank_anywhere_goes_to_review():
    assert vs.decide(clean(premier_best=None), TH).outcome == "review"


def test_trust_75_or_below_goes_to_review():
    assert vs.decide(clean(trust=75.0), TH).outcome == "review"
    assert vs.decide(clean(trust=75.1), TH).outcome == "approve"


def test_no_trust_rating_only_stops_anyone_when_switched_on():
    # 22 Nov 2026: the trust rating is read again (CSTracker through csst.at).
    # A player CSTracker doesn't know is approved by default; only the
    # "no trust rating goes to review" switch sends them to a mod.
    assert vs.decide(clean(trust=None), TH).outcome == "approve"
    assert vs.decide(clean(trust=None), vs.Thresholds(review_unknown_trust=True)).outcome == "review"


def test_bans():
    assert vs.decide(clean(vac_bans=1), TH).outcome == "review"
    assert vs.decide(clean(game_bans=1), TH).outcome == "review"
    assert vs.decide(clean(vac_bans=1, game_bans=1), TH).outcome == "deny"
    assert vs.decide(clean(vac_bans=3), TH).outcome == "deny"


def test_vaclive_is_instant_denial_even_with_great_rank():
    assert vs.decide(clean(vaclive_flags=1, premier_best=30000), TH).outcome == "deny"


def test_hours():
    assert vs.decide(clean(hours=99.0), TH).outcome == "deny"
    assert vs.decide(clean(hours=100.0), TH).outcome == "approve"


def test_private_profile_is_a_fix_not_a_denial():
    d = vs.decide(clean(profile_public=False, game_details_public=None, hours=None), TH)
    assert d.outcome == "fix" and "private" in d.fix[0]
    d = vs.decide(clean(game_details_public=False, hours=None), TH)
    assert d.outcome == "fix" and "game details" in d.fix[0]


def test_deny_beats_fix_and_review():
    ev = clean(profile_public=False, hours=None, vac_bans=2, trust=40.0)
    assert vs.decide(ev, TH).outcome == "deny"


def test_steam_unreachable_goes_to_review():
    ev = clean(profile_public=None, game_details_public=None, hours=None, vac_bans=None, game_bans=None)
    assert vs.decide(ev, TH).outcome == "review"


def test_alt_and_launcher_mismatch_and_faceit_mismatch_go_to_review():
    assert vs.decide(clean(), TH, duplicate_of="<@1>").outcome == "review"
    assert vs.decide(clean(), TH, launcher_steam_mismatch="76561198111111111").outcome == "review"
    assert vs.decide(clean(faceit_nickname="Real"), TH, typed_faceit="Other").outcome == "review"
    assert vs.decide(clean(faceit_nickname="Real"), TH, typed_faceit="real").outcome == "approve"


def test_unknown_vaclive_only_stops_anyone_when_switched_on():
    # 22 Nov 2026: VAC live flags are read again (CSTracker through csst.at).
    # By default not knowing is not a reason for a mod; with the switch on it
    # is. A count that does turn up always denies.
    assert vs.decide(clean(vaclive_flags=None), TH).outcome == "approve"
    strict = vs.Thresholds(review_unknown_vaclive=True)
    assert vs.decide(clean(vaclive_flags=None), strict).outcome == "review"
    assert vs.decide(clean(vaclive_flags=2), strict).outcome == "deny"


def test_steam_not_answering_about_hours_is_review_not_private():
    # 7 Oct 2026: profile public, but Steam gave no answer about playtime.
    d = vs.decide(clean(game_details_public=None, hours=None), TH)
    assert d.outcome == "review" and not d.fix and "hours" in d.review[0]


def test_rank_sources_down_never_denies():
    ev = clean(premier_best=None, trust=None, vaclive_flags=None)
    ev.sources = {"Steam": "ok", vs.VALVE_SOURCE: "error (timed out)", "Leetify API": "error (HTTP 500)"}
    assert vs.decide(ev, TH).outcome == "review"
