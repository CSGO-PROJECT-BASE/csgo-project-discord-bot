"""13 Dec 2026: a FastCup CS2 5v5 rating of 750+ meets the rank rule, read from
the public profile page of a link the player gives in the form. It only counts
when the profile is linked to the Steam account they applied with."""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestServer

from cogs import verify_sources as vs
from tests.test_verification import clean

SID = "76561198000000000"
OTHER = "76561198000009001"
TH = vs.Thresholds(premier_min=4000, faceit_min_level=2, min_hours=50, fastcup_min=750)


def page(rating, steam=SID):
    """Cut down from a real FastCup profile page (fastcup.net/cs2/id3451883)."""
    rating_part = ("" if rating is None else
                   '<div class="k29fw_userStatsItem__info"><!--[0--><span><!--[--><!--[0-->Rating <!--]-->'
                   f'<!--[-1--><b><!--[--><!--[0-->{rating}<!--]--><!--]--><!----></b><!----><!--]--></span></div>')
    steam_part = ("" if steam is None else
                  f'<div class="k29fw_userSocials__item"><a href="https://steamcommunity.com/profiles/{steam}" '
                  'aria-label="Steam" target="_blank">x</a></div>')
    return ("<html><head><title>someone profile · CS2 | FASTCUP</title></head><body>"
            '<span>Mode</span> <b>5v5</b> <span>Rank <b>1</b></span>'
            f"{rating_part}<span>Last seen 7 December</span>{steam_part}"
            '<a href="http://steamcommunity.com/groups/OfficialFC">group</a></body></html>')


# --- reading the link and the page ------------------------------------------

def test_profile_links_are_read():
    for typed in ("https://fastcup.net/cs2/id3451883", "fastcup.net/id3451883",
                  "https://cs2.fastcup.net/id3451883/stats", "FASTCUP.NET/cs2/id3451883?x=1"):
        assert vs.fastcup_profile_id(typed) == "3451883", typed
    for typed in ("", None, "N/A", "none", "https://faceit.com/en/players/x", "fastcup"):
        assert vs.fastcup_profile_id(typed) is None, typed
    assert vs.fastcup_profile_url("3451883") == "https://fastcup.net/cs2/id3451883"


def test_page_gives_rating_and_steam():
    assert vs.parse_fastcup_page(page(1476)) == (1476, SID)
    assert vs.parse_fastcup_page(page("1,016")) == (1016, SID)
    assert vs.parse_fastcup_page(page(None)) == (None, SID)
    assert vs.parse_fastcup_page(page(812, steam=None)) == (812, None)
    # Russian page
    ru = page(900).replace("Rating", "Рейтинг")
    assert vs.parse_fastcup_page(ru) == (900, SID)


# --- the decision -----------------------------------------------------------

def low_rank(**kw):
    # Premier below the bar, every season checked, no FACEIT account.
    return clean(premier_best=3000, **kw)


def test_fastcup_750_meets_the_rank_rule():
    ev = low_rank(fastcup_rating=750, fastcup_url="https://fastcup.net/cs2/id1")
    ev.sources[vs.FASTCUP_SOURCE] = "ok"
    d = vs.decide(ev, TH)
    assert d.outcome == "approve", d.reasons()
    assert any("FastCup rating 750" in p for p in d.passed)


def test_fastcup_below_750_is_denied_when_everything_was_checked():
    ev = low_rank(fastcup_rating=749, fastcup_url="https://fastcup.net/cs2/id1")
    ev.sources[vs.FASTCUP_SOURCE] = "ok"
    d = vs.decide(ev, TH)
    assert d.outcome == "deny"
    assert "FastCup 749" in d.deny[0] and "FastCup rating of 750" in d.deny[0]


def test_fastcup_profile_of_someone_else_goes_to_a_mod():
    ev = clean(fastcup_other_steam=OTHER, fastcup_url="https://fastcup.net/cs2/id1")
    d = vs.decide(ev, TH)
    assert d.outcome == "review"
    assert any(OTHER in r for r in d.review)


def test_unreadable_fastcup_never_denies():
    ev = low_rank(fastcup_url="https://fastcup.net/cs2/id1")
    ev.sources[vs.FASTCUP_SOURCE] = "error (HTTP 403)"
    d = vs.decide(ev, TH)
    assert d.outcome == "review", d.reasons()
    assert any("could not be read" in r and "id1" in r for r in d.review)


def test_no_fastcup_link_changes_nothing():
    assert vs.decide(clean(), TH).outcome == "approve"
    assert vs.decide(low_rank(), TH).outcome == "deny"


# --- the whole pipeline against a fake FastCup --------------------------------

def run(fastcup_status=200, fastcup_body=None, fastcup_id="123"):
    async def go():
        app = web.Application()
        seen = []

        async def profile(req):
            seen.append(req.path)
            return web.Response(text=fastcup_body or "", status=fastcup_status, content_type="text/html")

        async def summaries(req):
            return web.json_response({"response": {"players": [{"personaname": "P", "communityvisibilitystate": 3}]}})

        async def bans(req):
            return web.json_response({"players": [{"NumberOfVACBans": 0, "NumberOfGameBans": 0}]})

        async def owned(req):
            return web.json_response({"response": {"games": [{"appid": 730, "playtime_forever": 60 * 800}]}})

        app.router.add_get("/cs2/{pid}", profile)
        app.router.add_get("/steam/ISteamUser/GetPlayerSummaries/v2/", summaries)
        app.router.add_get("/steam/ISteamUser/GetPlayerBans/v1/", bans)
        app.router.add_get("/steam/IPlayerService/GetOwnedGames/v1/", owned)
        server = TestServer(app)
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        saved = (vs.STEAM_API, vs.STEAM_API_KEY, vs.RANK_HELPER_URL, vs.FACEIT_API_KEY,
                 vs.LEETIFY_API_KEY, vs.CSST_API_KEY, vs.FASTCUP)
        vs.STEAM_API, vs.STEAM_API_KEY = base + "/steam", "k"
        vs.RANK_HELPER_URL = ""
        vs.FACEIT_API_KEY = vs.LEETIFY_API_KEY = None
        vs.CSST_API_KEY = ""
        vs.FASTCUP = base
        try:
            ev = await vs.gather_evidence(SID, TH, fastcup_id)
            return ev, seen
        finally:
            (vs.STEAM_API, vs.STEAM_API_KEY, vs.RANK_HELPER_URL, vs.FACEIT_API_KEY,
             vs.LEETIFY_API_KEY, vs.CSST_API_KEY, vs.FASTCUP) = saved
            await server.close()

    return asyncio.run(go())


def test_pipeline_reads_fastcup_and_approves():
    ev, seen = run(fastcup_body=page(812))
    assert seen == ["/cs2/id123"]
    assert ev.fastcup_rating == 812 and ev.sources[vs.FASTCUP_SOURCE] == "ok"
    assert ev.fastcup_url.endswith("/cs2/id123")
    assert vs.decide(ev, TH).outcome == "approve"


def test_pipeline_other_steam_is_not_counted():
    ev, _ = run(fastcup_body=page(1300, steam=OTHER))
    assert ev.fastcup_rating is None and ev.fastcup_other_steam == OTHER


def test_pipeline_blocked_page_is_an_error_not_a_denial():
    ev, _ = run(fastcup_status=403, fastcup_body="blocked")
    assert ev.sources[vs.FASTCUP_SOURCE] == "error (HTTP 403)"
    assert ev.fastcup_rating is None


def test_pipeline_without_link_never_asks_fastcup():
    ev, seen = run(fastcup_body=page(900), fastcup_id=None)
    assert seen == [] and vs.FASTCUP_SOURCE not in ev.sources


def test_leetify_not_answering_sends_a_low_rank_to_a_mod():
    """22 Dec 2026 review: Esplay is only seen through Leetify, so no answer
    from Leetify (or no key) is never a reason to turn someone down."""
    for state in ("error (HTTP 503)", None):
        ev = low_rank()
        if state:
            ev.sources["Leetify API"] = state
        else:
            ev.sources.pop("Leetify API", None)
        d = vs.decide(ev, vs.Thresholds())
        assert d.outcome == "review" and "Esplay" in " ".join(d.review), state


def test_a_fastcup_link_the_bot_cannot_read_goes_to_a_mod():
    assert vs.fastcup_link_unreadable("N/A") is None and vs.fastcup_link_unreadable("") is None
    assert vs.fastcup_link_unreadable("https://fastcup.net/cs2/id3451883") is None
    typed = vs.fastcup_link_unreadable("my fastcup is TestPlayer77")
    assert typed == "my fastcup is TestPlayer77"
    ev = low_rank()
    ev.sources[vs.FASTCUP_SOURCE] = f"error (the bot could not read what they typed: {typed})"
    d = vs.decide(ev, vs.Thresholds())
    assert d.outcome == "review" and "TestPlayer77" in " ".join(d.review)
