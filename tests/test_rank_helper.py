"""The bot's side of our own rank helper (28 Sep 2026): Premier rating and
season medals straight from the CS2 game servers. Runs the whole evidence
pipeline against a fake helper and fake Steam. (4 Nov 2026: cstracker.gg
and csst.at are no longer asked at all.)"""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestServer

from cogs import verify_sources as vs
from tests.test_verification import clean

SID = "76561198000000077"


def fake(helper_answer, csstat_hits):
    app = web.Application()

    async def profile(req):
        if req.headers.get("Authorization") != "Bearer pw":
            return web.json_response({"ok": False, "error": "unauthorised"}, status=401)
        assert req.query["steamId"] == SID
        body = dict(helper_answer)
        return web.json_response(body, status=body.pop("_status", 200))

    async def summaries(req):
        return web.json_response({"response": {"players": [{"personaname": "P", "communityvisibilitystate": 3}]}})

    async def bans(req):
        return web.json_response({"players": [{"NumberOfVACBans": 0, "NumberOfGameBans": 0}]})

    async def owned(req):
        return web.json_response({"response": {"games": [{"appid": 730, "playtime_forever": 60 * 800}]}})

    app.router.add_get("/helper/v1/profile", profile)
    app.router.add_get("/steam/ISteamUser/GetPlayerSummaries/v2/", summaries)
    app.router.add_get("/steam/ISteamUser/GetPlayerBans/v1/", bans)
    app.router.add_get("/steam/IPlayerService/GetOwnedGames/v1/", owned)
    return app


def run_pipeline(helper_answer, token="pw"):
    hits = []

    async def go():
        server = TestServer(fake(helper_answer, hits))
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        saved = (vs.STEAM_API, vs.STEAM_API_KEY, vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN,
                 vs.FACEIT_API_KEY, vs.LEETIFY_API_KEY)
        vs.STEAM_API, vs.STEAM_API_KEY = base + "/steam", "k"
        vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN = base + "/helper", token
        vs.FACEIT_API_KEY = vs.LEETIFY_API_KEY = None
        try:
            ev = await vs.gather_evidence(SID, vs.Thresholds())
            return ev, vs.decide(ev, vs.Thresholds())
        finally:
            (vs.STEAM_API, vs.STEAM_API_KEY, vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN,
             vs.FACEIT_API_KEY, vs.LEETIFY_API_KEY) = saved
            await server.close()

    ev, d = asyncio.run(go())
    return ev, d, hits


def test_current_premier_from_valve_approves_without_other_sites():
    ev, d, hits = run_pipeline({"ok": True, "premier": 9100, "medals": []})
    assert ev.premier_best == 9100 and ev.sources[vs.VALVE_SOURCE] == "ok"
    # 4 Nov 2026: the two tracker sites are never asked.
    assert "cstracker.gg" not in ev.sources and "csst.at" not in ev.sources
    assert ev.vaclive_flags is None
    assert d.outcome == "approve", d.review
    # 22 Nov 2026: VAC live flags are read again (CSTracker through csst.at),
    # so the "unknown VAC live goes to review" switch works again when on.
    strict = vs.decide(ev, vs.Thresholds(review_unknown_vaclive=True))
    assert strict.outcome == "review", strict.review


def test_old_season_medal_from_valve_approves():
    # This season 3,000, but season 2's medal is blue (10,000+).
    ev, d, _ = run_pipeline({"ok": True, "premier": 3000, "medals": [{"season": 1, "colour": 0}, {"season": 2, "colour": 3}]})
    assert ev.season_medals == {"2": 3}
    assert d.outcome == "approve", d.review


def test_low_premier_but_faceit_peak_unknown_is_a_mods_call():
    ev, d, _ = run_pipeline({"ok": True, "premier": 3000, "medals": [{"season": 3, "colour": 1}]})
    # FACEIT is not asked in this test, so a best ever FACEIT level is unknown.
    assert d.outcome == "review" and "FACEIT level" in d.review[0], d.review


def test_low_everywhere_with_no_faceit_account_is_denied():
    ev = clean(premier_best=None)
    ev.premier_best = 3000
    ev.season_medals = {"3": 1}
    ev.sources = {"Steam": "ok", vs.VALVE_SOURCE: "ok", "FACEIT API": "not found", "Leetify API": "not found"}
    assert vs.decide(ev, vs.Thresholds()).outcome == "deny"


def test_light_blue_medal_is_a_mods_call():
    _, d, _ = run_pipeline({"ok": True, "premier": None, "medals": [{"season": 4, "colour": 2}]})
    assert d.outcome == "review"


def test_wrong_password_is_reported_and_falls_back():
    ev, d, _ = run_pipeline({"ok": True, "premier": 20000, "medals": []}, token="nope")
    assert ev.sources[vs.VALVE_SOURCE] == "error (wrong RANK_HELPER_TOKEN)"
    assert d.outcome == "review"   # nothing could check the rank, so a person decides


def test_trust_rating_is_only_a_hint():
    ev = clean(trust=None)
    assert vs.decide(ev, vs.Thresholds()).outcome == "approve"
    assert vs.decide(clean(trust=60.0), vs.Thresholds()).outcome == "review"


NOT_FRIEND = {"_status": 409, "ok": False, "notFriend": True, "helperSteamId": "76561198000009003",
              "error": "the player has not added the helper account as a Steam friend"}


def test_not_a_friend_yet_is_a_fix_with_the_link():
    ev, d, _ = run_pipeline(NOT_FRIEND)
    assert ev.valve_friend_needed == "76561198000009003"
    assert d.outcome == "fix", (d.fix, d.review)
    assert "steamcommunity.com/id/your-helper-account" in d.fix[0]


def test_not_a_friend_does_not_matter_when_faceit_passes():
    ev = clean(premier_best=None, faceit_best_level=8, faceit_best_source="FACEIT API (cs2)")
    ev.valve_friend_needed = "76561198000009003"
    assert vs.decide(ev, vs.Thresholds()).outcome == "approve"


def test_leetify_match_history_counts():
    """Leetify's profile says 5,000 right now, but a recent Premier match
    ended on 8,200, so the player passes without adding the helper.

    4 Nov 2026: shaped like Leetify's real answer (official docs): the ranks
    after each match sit in the profile's "recent_matches" list."""
    async def go():
        app = web.Application()

        async def profile(req):
            assert req.headers["_leetify_key"] == "lk"
            return web.json_response({
                "ranks": {"premier": 5000, "faceit": 2},
                "bans": [],
                "recent_matches": [
                    {"rank": 8200, "rank_type": "matchmaking", "data_source": "matchmaking", "map_name": "de_mirage"},
                    {"rank": 15, "rank_type": "matchmaking_competitive", "data_source": "matchmaking", "map_name": "de_nuke"},
                    {"rank": 2100, "rank_type": "faceit", "data_source": "faceit", "map_name": "de_inferno"},
                    {"rank": 9999, "rank_type": "matchmaking_wingman", "data_source": "matchmaking", "map_name": "de_vertigo"},
                ],
            })

        app.router.add_get("/v3/profile", profile)
        server = TestServer(app)
        await server.start_server()
        saved = (vs.LEETIFY_API, vs.LEETIFY_API_KEY)
        vs.LEETIFY_API, vs.LEETIFY_API_KEY = str(server.make_url("")).rstrip("/"), "lk"
        try:
            ev = vs.Evidence(steam_id=SID)
            async with __import__("aiohttp").ClientSession() as session:
                await vs.check_leetify_api(session, ev)
            return ev
        finally:
            vs.LEETIFY_API, vs.LEETIFY_API_KEY = saved
            await server.close()

    ev = asyncio.run(go())
    assert ev.premier_best == 8200 and ev.premier_best_source == "Leetify API recent matches"
    assert ev.sources["Leetify API"] == "ok"


def test_leetify_premier_picker():
    pick = vs.leetify_best_premier
    assert pick(None) is None
    assert pick([{"rank": 14, "rank_type": "matchmaking"}]) is None          # old Competitive rank
    assert pick([{"rank": 12836, "rank_type": "premier"}]) == 12836
    assert pick([{"rank": 7600}, {"rank": 7400}]) == 7600                     # no type, thousands = Premier
    assert pick([{"rank": 1800, "data_source": "faceit"}]) is None            # FACEIT Elo is not Premier


def test_anyone_not_approved_is_told_to_add_the_helper():
    from cogs import verification as V
    from tests.test_flow import setup, ev_with
    import storage

    async def go():
        g, m, cog = setup()
        rec = storage.data["verification"]["records"].setdefault("555", {"steam_id": SID, "answers": {}, "submitted_at": 1})
        saved = vs.RANK_HELPER_URL
        vs.RANK_HELPER_URL = "http://helper"
        try:
            ev = ev_with(trust=60.0)            # goes to a mod
            text = await cog.apply_outcome(g, m, rec, ev, vs.decide(ev, vs.Thresholds()))
            assert "While you wait" in text and "steamcommunity.com/id/your-helper-account" in text
            ev.sources[vs.VALVE_SOURCE] = "ok"  # helper already saw them: no need to ask
            rec["status"] = None
            text = await cog.apply_outcome(g, m, rec, ev, vs.decide(ev, vs.Thresholds()))
            assert "your-helper-account" not in text
        finally:
            vs.RANK_HELPER_URL = saved
    asyncio.run(go())
