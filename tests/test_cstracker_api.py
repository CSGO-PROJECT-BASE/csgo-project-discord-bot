"""CSTracker's suspected cheater score through csst.at's official API
(22 Nov 2026). Runs the whole evidence pipeline against a fake csst.at, a fake
rank helper and fake Steam, using the answer shape csst.at really sends."""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestServer

from cogs import verify_sources as vs

SID = "76561198000000088"


def tracker_answer(score, vaclive=0, red=(), factors=None):
    stats = {
        "kd_ratio": {"value": 1.2, "sus_factor": "normal"},
        "crosshair_placement_degrees": {"value": 2.9, "sus_factor": "normal"},
        "spotting_to_damage_ms": {"value": 600.0, "sus_factor": "normal"},
        "vaclive_count": {"value": vaclive, "sus_factor": "red" if vaclive else "normal"},
    }
    for key in red:
        stats[key] = {"value": 1.0, "sus_factor": "red"}
    return {
        "steamid": SID,
        "trust_rating": {
            "score": score,
            "updated_at": "2026-11-19T13:14:18Z",
            "factors": factors if factors is not None else [
                {"explanation": "FACEIT ELO", "impact_percent": 21.7},
                {"explanation": "K/D ratio", "impact_percent": -2.4},
                {"explanation": "Reaction time", "impact_percent": -30.5},
            ],
        },
        "telemetry": {"match_count": 40, "stats": stats},
        "matches": [],
    }


def fake(tracker_status, tracker_body, seen):
    app = web.Application()

    async def cstracker(req):
        seen.append((req.match_info["sid"], req.headers.get("Authorization")))
        if req.headers.get("Authorization") != "Bearer csst-key":
            return web.Response(status=401)
        if tracker_status != 200:
            return web.Response(status=tracker_status, text="CSTracker request failed")
        return web.json_response(tracker_body)

    async def profile(req):
        return web.json_response({"ok": True, "premier": 12000, "medals": []})

    async def summaries(req):
        return web.json_response({"response": {"players": [{"personaname": "P", "communityvisibilitystate": 3}]}})

    async def bans(req):
        return web.json_response({"players": [{"NumberOfVACBans": 0, "NumberOfGameBans": 0}]})

    async def owned(req):
        return web.json_response({"response": {"games": [{"appid": 730, "playtime_forever": 60 * 900}]}})

    app.router.add_get("/csst/{sid}/cstracker", cstracker)
    app.router.add_get("/helper/v1/profile", profile)
    app.router.add_get("/steam/ISteamUser/GetPlayerSummaries/v2/", summaries)
    app.router.add_get("/steam/ISteamUser/GetPlayerBans/v1/", bans)
    app.router.add_get("/steam/IPlayerService/GetOwnedGames/v1/", owned)
    return app


def run(tracker_status=200, tracker_body=None, key="csst-key", th=None):
    seen = []
    th = th or vs.Thresholds()

    async def go():
        server = TestServer(fake(tracker_status, tracker_body, seen))
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        names = ("STEAM_API", "STEAM_API_KEY", "RANK_HELPER_URL", "RANK_HELPER_TOKEN",
                 "FACEIT_API_KEY", "LEETIFY_API_KEY", "CSST_API", "CSST_API_KEY")
        saved = {n: getattr(vs, n) for n in names}
        vs.STEAM_API, vs.STEAM_API_KEY = base + "/steam", "k"
        vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN = base + "/helper", "pw"
        vs.FACEIT_API_KEY = vs.LEETIFY_API_KEY = None
        vs.CSST_API, vs.CSST_API_KEY = base + "/csst", key
        try:
            ev = await vs.gather_evidence(SID, th)
            return ev, vs.decide(ev, th)
        finally:
            for n, v in saved.items():
                setattr(vs, n, v)
            await server.close()

    ev, d = asyncio.run(go())
    return ev, d, seen


def test_high_trust_approves_and_is_shown_as_passed():
    ev, d, seen = run(tracker_body=tracker_answer(92))
    assert seen == [(SID, "Bearer csst-key")]
    assert ev.trust == 92 and ev.trust_source == vs.CSTRACKER_SOURCE
    assert ev.vaclive_flags == 0
    assert ev.sources[vs.CSTRACKER_SOURCE] == "ok"
    assert d.outcome == "approve", d.review
    assert any("CSTracker trust rating 92%" in p for p in d.passed)
    assert "No VAC live flags." in d.passed


def test_low_trust_goes_to_a_mod_with_reasons_worst_first():
    ev, d, _ = run(tracker_body=tracker_answer(40, red=["spotting_to_damage_ms", "average_aim_offset_degrees"]))
    assert d.outcome == "review"
    text = " ".join(d.review)
    assert "40%" in text and "75% or below" in text
    assert text.index("Reaction time -30.5%") < text.index("K/D ratio -2.4%")
    assert "FACEIT ELO" not in text  # only things that lowered it
    assert "reaction time (seen to first damage)" in text and "aim offset" in text


def test_exactly_at_the_line_goes_to_a_mod():
    _, d, _ = run(tracker_body=tracker_answer(75))
    assert d.outcome == "review"


def test_vac_live_flag_is_a_denial():
    ev, d, _ = run(tracker_body=tracker_answer(90, vaclive=1))
    assert ev.vaclive_flags == 1
    assert d.outcome == "deny"
    assert any("VAC live" in r for r in d.deny)
    # The VAC live count is not also listed as a red stat.
    assert "VAC live count" not in ev.red_signs


def test_player_not_on_cstracker_is_not_held_up():
    ev, d, _ = run(tracker_status=404)
    assert ev.trust is None and ev.vaclive_flags is None
    assert ev.sources[vs.CSTRACKER_SOURCE].startswith("not found")
    assert d.outcome == "approve", d.review
    strict = vs.decide(ev, vs.Thresholds(review_unknown_trust=True))
    assert strict.outcome == "review"


def test_wrong_key_and_outage_never_deny():
    ev, d, _ = run(tracker_body=tracker_answer(10), key="wrong")
    assert "CSST_API_KEY" in ev.sources[vs.CSTRACKER_SOURCE]
    assert ev.trust is None and d.outcome == "approve", d.review
    ev, d, _ = run(tracker_status=502)
    assert ev.sources[vs.CSTRACKER_SOURCE] == "error (csst.at answered HTTP 502)"
    assert d.outcome == "approve", d.review


def test_no_key_means_not_asked():
    ev, d, seen = run(tracker_body=tracker_answer(10), key="")
    assert seen == [] and vs.CSTRACKER_SOURCE not in ev.sources
    assert d.outcome == "approve"


def test_odd_answer_does_not_break_the_check():
    ev, d, _ = run(tracker_body={"steamid": SID, "trust_rating": {"score": "n/a", "factors": "x"},
                                 "telemetry": {"stats": {"vaclive_count": "?"}}})
    assert ev.trust is None and ev.vaclive_flags is None
    assert d.outcome == "approve", d.review
