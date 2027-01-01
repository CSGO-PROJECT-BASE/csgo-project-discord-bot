"""14 Dec 2026: Esportal's players moved to Esplay. An Esplay rating counts for
the rank rule (any rating by default, like Esportal Silver), read from the
Esplay matches in Leetify's recent_matches list."""
from cogs import verify_sources as vs
from tests.test_verification import clean
from tests.test_fastcup import low_rank

TH = vs.Thresholds(premier_min=4000, faceit_min_level=2, min_hours=50, fastcup_min=750, esplay_min=1)

MATCHES = [
    {"data_source": "esplay", "rank": 1450, "rank_type": None},
    {"data_source": "esplay", "rank": 1517, "rank_type": None},
    {"data_source": "matchmaking", "rank": 3800, "rank_type": "premier"},
    {"data_source": "faceit", "rank": 2, "rank_type": "faceit"},
    {"data_source": "renown", "rank": 0, "rank_type": None},
]


def test_best_esplay_rating_is_picked_from_leetify_matches():
    assert vs.leetify_best_esplay(MATCHES) == 1517
    assert vs.leetify_best_esplay([{"data_source": "Esportal", "rank": 1200}]) == 1200
    assert vs.leetify_best_esplay([{"data_source": "matchmaking", "rank": 9000}]) is None
    assert vs.leetify_best_esplay(None) is None


def test_esplay_ratings_are_not_mistaken_for_premier():
    # Before 14 Dec an Esplay 1,517 with no rank_type counted as "Premier 1,517".
    assert vs.leetify_best_premier(MATCHES) == 3800


def test_any_esplay_rating_meets_the_rank_rule():
    ev = low_rank()
    ev.offer_esplay(1093, "Leetify API recent Esplay matches")
    d = vs.decide(ev, TH)
    assert d.outcome == "approve", d.reasons()
    assert any("Esplay rating 1,093" in p for p in d.passed)


def test_esplay_minimum_can_be_raised():
    ev = low_rank()
    ev.offer_esplay(1093, "Leetify API recent Esplay matches")
    strict = vs.Thresholds(premier_min=4000, faceit_min_level=2, min_hours=50, esplay_min=1200)
    d = vs.decide(ev, strict)
    assert d.outcome == "deny"
    assert "Esplay 1,093" in d.deny[0] and "Esplay rating of 1,200" in d.deny[0]


def test_denial_tells_esplay_players_how_to_be_seen():
    d = vs.decide(low_rank(), TH)
    assert d.outcome == "deny"
    assert "any Esplay rating" in d.deny[0] and "Leetify" in d.deny[0]


def test_esplay_is_merged_from_the_leetify_part():
    ev = vs.Evidence(steam_id="1")
    part = vs.Evidence(steam_id="1")
    part.offer_esplay(1600, "Leetify API recent Esplay matches")
    vs._merge_part(ev, part)
    assert ev.esplay_best == 1600 and "Esplay 1,600" in vs.rank_summary(ev)
