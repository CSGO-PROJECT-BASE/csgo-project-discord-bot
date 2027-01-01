"""20 Dec 2026: a cheater check that does not answer (CSTracker, CrossBan) is
not the same as a clean one. Re-checks never let anyone in on it, and new
applications go to a mod when staff switch that on."""
import asyncio
import json
import time
import types

import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import crossban_api
import test_flow as F
import storage
from cogs import verification as V, verify_common, verify_recheck
from cogs import verify_sources as vs

CST, CB = vs.CSTRACKER_SOURCE, "CrossBan"
ON = vs.Thresholds(review_no_answer=True)
SID = "76561198000088881"


def person(**sources):
    ev = F.ev_with(steam_id=SID)
    ev.sources.update({"Steam": "ok", CST: "ok", CB: "ok"})
    ev.sources.update(sources)
    return ev


class Sites:
    """CSTracker and CrossBan as the bot sees them. `answers` is the list of
    what comes back, one per question; the last one stays."""

    def __init__(self, monkeypatch, cst=("ok",), cb=("ok",), trust=None, vaclive=None, bans=()):
        self.cst, self.cb = list(cst), list(cb)
        self.trust, self.vaclive, self.bans = trust, vaclive, list(bans)
        self.asked, self.waits, self.people = [], [], []
        self.on_wait = None

        async def gather(steam_id, th, **kw):
            self.people.append(steam_id)
            ev = F.ev_with(steam_id=steam_id)
            ev.sources["Steam"] = "ok"
            await check_cst(None, ev)
            return ev

        async def check_cst(session, ev):
            self.asked.append(CST)
            answer = self.cst.pop(0) if len(self.cst) > 1 else self.cst[0]
            ev.sources[CST] = answer
            if answer == "ok":
                ev.offer_trust(self.trust, CST)
                ev.offer_vaclive(self.vaclive)

        async def crossban(steam_id, discord_id=None):
            self.asked.append(CB)
            part = vs.Evidence(steam_id=steam_id)
            answer = self.cb.pop(0) if len(self.cb) > 1 else self.cb[0]
            part.sources[CB] = answer
            if answer == "ok":
                part.crossbans = list(self.bans)
            return part

        async def sleep(seconds, *a):
            self.waits.append(seconds)
            if self.on_wait:
                self.on_wait()

        async def not_ours(*a, **k):
            return False

        async def resolve(text):
            return SID, "Tester"
        monkeypatch.setattr(vs, "gather_evidence", gather)
        monkeypatch.setattr(vs, "check_cstracker_api", check_cst)
        monkeypatch.setattr(vs, "crossban_part", crossban)
        for module in (V, verify_recheck):
            monkeypatch.setattr(module, "is_our_own_account", not_ours)
            monkeypatch.setattr(module, "asyncio", types.SimpleNamespace(**{**vars(asyncio), "sleep": sleep}))
        monkeypatch.setattr(V, "resolve_steam_input", resolve)


DOWN = "error (TimeoutError)"
BUSY = "error (csst.at says too many requests, try Recheck later)"


@pytest.fixture(autouse=True)
def tidy():
    conf, recs = verify_common.vconf(), storage.data["verification"]["records"]
    players = storage.data.setdefault("players", {})
    old, old_recs, old_players = dict(conf), dict(recs), dict(players)
    recs.clear(), players.pop("555", None)
    storage.data["verification"].pop("no_answer_notice", None)
    yield
    conf.clear(), conf.update(old), recs.clear(), recs.update(old_recs)
    players.clear(), players.update(old_players)
    storage.data["verification"].pop("no_answer_notice", None)


def denied(status="denied", reasons=("3 VAC live flag(s)",), uid="555", **extra):
    rec = {"status": status, "decided_by": "automatic", "decided_at": 5, "steam_id": SID, "answers": {},
           "submitted_at": 1, "reapply_after": 9e12, "reasons": list(reasons), **extra}
    storage.data["verification"]["records"][uid] = rec
    return rec


def ready():
    g, m, cog = F.setup()

    async def invite(member, rec):
        return {"code": "ABCD"}
    cog.fetch_invite = invite
    return g, m, cog


# ---- the rule ---------------------------------------------------------------

def test_no_answer_goes_to_a_mod_only_when_switched_on():
    for source, word in ((CST, "cheater rating"), (CB, "ban list")):
        ev = person(**{source: DOWN})
        assert vs.decide(ev, vs.Thresholds()).outcome == "approve"
        decision = vs.decide(ev, ON)
        assert decision.outcome == "review" and "did not answer" in decision.review[0] and word in decision.review[0]


def test_unknown_to_cstracker_or_not_set_up_is_an_answer():
    for sources in ({CST: "not found (CSTracker does not know this player)"}, {CB: "not set up"}):
        assert vs.decide(person(**sources), ON).outcome == "approve"
    bare = F.ev_with(steam_id=SID)
    bare.sources = {}                       # no keys in .env: nothing was asked
    assert vs.decide(bare, ON).outcome == "approve"


def test_switch_is_off_until_staff_turn_it_on():
    verify_common.vconf().pop("review_no_answer", None)
    assert verify_common.thresholds().review_no_answer is False
    verify_common.vconf()["review_no_answer"] = True
    assert verify_common.thresholds().review_no_answer is True


# ---- recheckall -------------------------------------------------------------

@pytest.mark.parametrize("silent", [dict(cst=[DOWN]), dict(cst=[BUSY]), dict(cb=["error (500)"]),
                                    dict(cst=["error (csst.at refused the bot's CSST_API_KEY, HTTP 401)"])])
@pytest.mark.parametrize("switch", [False, True])
def test_recheckall_leaves_people_turned_down_when_a_site_is_silent(monkeypatch, silent, switch):
    verify_common.vconf()["review_no_answer"] = switch
    Sites(monkeypatch, **silent)
    g, m, cog = ready()
    rec = denied()
    before = dict(rec)
    out = asyncio.run(cog.recheck_denied(g))
    assert out["no_answer"] == ["555"] and not out["approve"] and not out["review"]
    assert rec == before and not m.dms and g.roles[1] not in m.roles
    assert "could not be checked" in cog.recheck_summary(out) and "stay turned down" in cog.recheck_summary(out)


def test_recheckall_asks_again_and_uses_the_answer(monkeypatch):
    sites = Sites(monkeypatch, cst=[BUSY, BUSY, "ok"], vaclive=2)
    g, m, cog = ready()
    denied()
    out = asyncio.run(cog.recheck_denied(g))
    assert out["still_denied"] == 1 and not out["no_answer"]
    assert sites.waits == list(V.ASK_AGAIN_SECONDS[:2])
    assert sites.asked == [CST, CB, CST, CST]      # CrossBan had answered, so it is left alone


def test_recheckall_lets_in_who_really_passes(monkeypatch):
    Sites(monkeypatch, cst=[DOWN, "ok"], trust=99.0, vaclive=0)
    g, m, cog = ready()
    rec = denied(reasons=["low rank"])

    async def run():
        out = await cog.recheck_denied(g)
        await asyncio.sleep(0.02)
        return out
    assert asyncio.run(run())["approve"] == ["555"] and rec["status"] == "approved"


def test_recheckall_goes_slowly_and_stops_when_a_site_is_down(monkeypatch):
    sites = Sites(monkeypatch, cst=[DOWN])
    g, m, cog = ready()
    for uid in range(1, 11):
        g.members[uid] = F.Member(uid, g)
        denied(uid=str(uid))
    out = asyncio.run(cog.recheck_denied(g))
    assert len(out["no_answer"]) == 3 and out["not_asked"] == 7 and len(sites.people) == 3
    assert sites.waits.count(verify_recheck.RECHECK_GAP_SECONDS) == 2 and verify_recheck.RECHECK_GAP_SECONDS >= 15
    assert "7 more were not looked at" in cog.recheck_summary(out)
    assert all(r["status"] == "denied" for r in storage.data["verification"]["records"].values())


def test_recheckall_leaves_what_staff_decided_meanwhile(monkeypatch):
    sites = Sites(monkeypatch, cst=[DOWN, "ok"])
    g, m, cog = ready()
    rec = denied()
    sites.on_wait = lambda: rec.update(decided_by="99", decided_at=77, reasons=["by hand"])
    out = asyncio.run(cog.recheck_denied(g))
    assert out["meanwhile"] == 1 and not out["approve"] and rec["reasons"] == ["by hand"]


# ---- one recheck (the command and the button) -------------------------------

@pytest.mark.parametrize("status", ["denied", "review", "approved", "fix"])
@pytest.mark.parametrize("silent", [dict(cst=[DOWN]), dict(cb=["error (429)"])])
@pytest.mark.parametrize("switch", [False, True])
def test_single_recheck_changes_nothing_when_a_site_is_silent(monkeypatch, status, silent, switch):
    verify_common.vconf()["review_no_answer"] = switch
    sites = Sites(monkeypatch, **silent)
    g, m, cog = ready()
    rec = denied(status=status)
    before, roles = dict(rec), list(m.roles)
    text = asyncio.run(cog.recheck(g, "555"))
    assert "did not answer, so I changed nothing" in text and status in text
    assert rec == before and m.roles == roles and not m.dms
    assert sites.waits == list(V.ASK_AGAIN_SECONDS)


def test_single_recheck_still_turns_down_on_what_is_known(monkeypatch):
    sites = Sites(monkeypatch, cst=["ok"], vaclive=1, cb=[DOWN])
    g, m, cog = ready()
    rec = denied(status="review")
    assert "Denied" in asyncio.run(cog.recheck(g, "555"))
    assert rec["status"] == "denied" and not sites.waits


def test_single_recheck_leaves_a_staff_decision_and_runs_once(monkeypatch):
    sites = Sites(monkeypatch, cst=[DOWN, "ok"])
    g, m, cog = ready()
    rec = denied(status="review")
    sites.on_wait = lambda: rec.update(status="denied", decided_by="99", decided_at=77)
    assert "changed nothing" in asyncio.run(cog.recheck(g, "555"))
    assert rec["decided_by"] == "99" and rec["status"] == "denied"
    cog._applying = {"555"}
    assert "being checked right now" in asyncio.run(cog.recheck(g, "555"))


# ---- new applications -------------------------------------------------------

def apply(cog, g, m):
    said = []

    async def quiet(*a, **k):
        said.extend(a)
    inter = types.SimpleNamespace(user=m, guild=g, response=types.SimpleNamespace(defer=quiet),
                                  followup=types.SimpleNamespace(send=quiet))

    async def run():
        await cog.process_application(inter, {"steam": "x", "faceit": "", "found": "a", "hopes": "b"})
        await asyncio.sleep(0.02)
    asyncio.run(run())
    return said


def test_new_player_switch_on_is_asked_again_then_goes_to_a_mod(monkeypatch):
    verify_common.vconf()["review_no_answer"] = True
    sites = Sites(monkeypatch, cst=[BUSY])
    g, m, cog = ready()
    said = apply(cog, g, m)
    rec = storage.data["verification"]["records"]["555"]
    assert rec["status"] == "review" and "CSTracker did not answer" in rec["reasons"][0]
    assert sites.waits[:3] == [20, 60, 120] and sites.asked.count(CST) == 4 and sites.asked.count(CB) == 1
    assert len(said) == 2 and "isn't answering" in said[0] and "quick check by an admin" in said[1]
    assert g.roles[1] not in m.roles


def test_new_player_switch_on_passes_when_the_site_answers_after_all(monkeypatch):
    verify_common.vconf()["review_no_answer"] = True
    Sites(monkeypatch, cst=[DOWN, "ok"], cb=[DOWN, "ok"], trust=95.0, vaclive=0)
    g, m, cog = ready()
    apply(cog, g, m)
    assert storage.data["verification"]["records"]["555"]["status"] == "approved"


def notices(g):
    """What stands in the review channel now: (text, was it edited)."""
    return [(m.edited or {}).get("content") or m.content for m, _ in g.chans[11].sent]


def test_new_player_is_let_in_after_the_tries_and_the_mods_get_one_notice(monkeypatch):
    verify_common.vconf().pop("review_no_answer", None)      # as it is out of the box
    sites = Sites(monkeypatch, cst=[DOWN])
    g, m, cog = ready()
    said = apply(cog, g, m)
    rec = storage.data["verification"]["records"]["555"]
    assert rec["status"] == "approved" and g.roles[1] in m.roles and rec["owed_checks"] == [CST]
    assert sites.waits[:3] == [20, 60, 120] and "isn't answering" in said[0]
    assert len(notices(g)) == 1
    for part in ("<@555>", "CSTracker did not answer", "/cs verify recheck"):
        assert part in notices(g)[0]


def test_no_notice_when_the_site_answered_after_all(monkeypatch):
    Sites(monkeypatch, cst=[DOWN, "ok"], trust=95.0, vaclive=0)
    g, m, cog = ready()
    apply(cog, g, m)
    rec = storage.data["verification"]["records"]["555"]
    assert rec["status"] == "approved" and "owed_checks" not in rec and not notices(g)


def unchecked(cog, g, uids, names=(CST,)):
    async def run():
        for uid in uids:
            g.members[uid] = F.Member(uid, g)
            denied(status="approved", uid=str(uid), steam_name=f"S{uid}", steam_id=f"7656119{uid:010d}")
            await cog.let_in_unchecked(g, str(uid), list(names))
    asyncio.run(run())
    cog.__dict__.pop("_notice_lock", None)      # each asyncio.run has its own loop


def owed_round(cog, g):
    asyncio.run(cog.check_owed(g))
    cog.__dict__.pop("_notice_lock", None)


def test_a_long_outage_is_one_message_not_dozens(monkeypatch):
    sites = Sites(monkeypatch, cst=[DOWN])
    g, m, cog = ready()
    unchecked(cog, g, range(1, 61))
    assert len(notices(g)) == 1
    text = notices(g)[0]
    assert len(text) < 2000 and "<@1>" in text and "and 35 more" in text
    owed_round(cog, g)
    assert sites.asked == [CST] * 3 and len(notices(g)) == 1      # still down: three tries, nothing posted
    storage.data["verification"]["no_answer_notice"]["at"] -= 25 * 3600
    unchecked(cog, g, [99])
    assert len(notices(g)) == 2 and "<@1>" not in notices(g)[1]


def test_later_check_is_quiet_when_nothing_is_found(monkeypatch):
    Sites(monkeypatch, cst=["ok"], trust=95.0, vaclive=0)
    g, m, cog = ready()
    unchecked(cog, g, [1, 2])
    owed_round(cog, g)
    recs = storage.data["verification"]["records"]
    assert len(notices(g)) == 1 and notices(g)[0].count("checked since, nothing found") == 2
    assert "owed_checks" not in recs["1"] and recs["1"]["status"] == "approved"


@pytest.mark.parametrize("found,names,word", [
    (dict(vaclive=2), [CST], "VAC live"), (dict(trust=20.0), [CST], "cheater score"),
    (dict(bans=[{"guild_name": "Other", "reason": "wallhack"}]), [CB], "wallhack")])
def test_later_check_tells_the_mods_when_something_bad_comes_out(monkeypatch, found, names, word):
    Sites(monkeypatch, **found)
    g, m, cog = ready()
    unchecked(cog, g, [1], names)
    owed_round(cog, g)
    owed_round(cog, g)
    rec = storage.data["verification"]["records"]["1"]
    assert len(notices(g)) == 2 and word in notices(g)[1] and "Please look at <@1>" in notices(g)[1]
    assert rec["status"] == "approved" and "owed_checks" not in rec      # only told: access stays


def test_not_known_to_cstracker_later_on_is_fine(monkeypatch):
    Sites(monkeypatch, cst=["not found (CSTracker does not know this player)"])
    g, m, cog = ready()
    unchecked(cog, g, [1])
    owed_round(cog, g)
    assert len(notices(g)) == 1 and "nothing found" in notices(g)[0]


def test_one_silent_site_does_not_hold_up_the_other(monkeypatch):
    sites = Sites(monkeypatch, cst=[DOWN], cb=["ok"])
    g, m, cog = ready()
    unchecked(cog, g, [1, 2], (CST, CB))
    owed_round(cog, g)
    recs = storage.data["verification"]["records"]
    assert recs["1"]["owed_checks"] == recs["2"]["owed_checks"] == [CST]
    assert sites.asked.count(CST) == 2 and sites.asked.count(CB) == 2


def test_later_check_leaves_people_staff_dealt_with_and_gives_up_after_a_week(monkeypatch):
    sites = Sites(monkeypatch, cst=[DOWN])
    g, m, cog = ready()
    unchecked(cog, g, [1, 2, 3])
    recs = storage.data["verification"]["records"]
    recs["1"]["status"] = "denied"
    del g.members[2]
    recs["3"]["owed_since"] -= 8 * 86400
    owed_round(cog, g)
    assert not sites.asked and not any("owed_checks" in recs[u] for u in "123")
    assert len(notices(g)) == 2 and "has not answered for 7 days" in notices(g)[1]


def test_staff_recheck_settles_the_notice(monkeypatch):
    Sites(monkeypatch, cst=["ok"], trust=95.0, vaclive=0)
    g, m, cog = ready()
    unchecked(cog, g, [555])

    async def run():
        assert "Approved" in await cog.recheck(g, "555")
        await asyncio.sleep(0.02)
    asyncio.run(run())
    assert "owed_checks" not in storage.data["verification"]["records"]["555"]
    assert "checked again by staff" in notices(g)[0]


def test_a_deleted_notice_is_posted_again(monkeypatch):
    Sites(monkeypatch)
    g, m, cog = ready()
    unchecked(cog, g, [1])
    g.chans[11].sent.clear()
    unchecked(cog, g, [2])
    assert len(notices(g)) == 1 and "<@1>" in notices(g)[0] and "<@2>" in notices(g)[0]


def test_staff_decision_during_the_wait_stands(monkeypatch):
    verify_common.vconf()["review_no_answer"] = True
    sites = Sites(monkeypatch, cst=[DOWN, "ok"])
    g, m, cog = ready()
    records = storage.data["verification"]["records"]
    sites.on_wait = lambda: records["555"].update(status="denied", decided_by="99", decided_at=77)
    said = apply(cog, g, m)
    assert records["555"]["status"] == "denied" and g.roles[1] not in m.roles
    assert "staff member dealt with" in said[-1]


def test_settings_show_the_switch():
    from cogs.verify_commands import StaffCommands
    said = []

    async def send(text, **k):
        said.append(text)
    inter = types.SimpleNamespace(response=types.SimpleNamespace(send_message=send), guild=None)
    cog = types.SimpleNamespace(requirement_lines=StaffCommands.requirement_lines)
    for on, words in ((True, "then goes to a mod"), (False, "let in, with a notice for the mods")):
        asyncio.run(StaffCommands.settings.callback(cog, inter, review_no_answer=on))
        assert words in said[-1] and len(said[-1]) < 2000


# ---- "all fine" with rubbish in it (20 Dec 2026, second look) ----------------

RATING = {"score": 92, "factors": []}
NUMBERS = {"match_count": 40, "stats": {"vaclive_count": {"value": 0}}}


def real_sites(cst="{}", cb="[]", cb_status=200,
               steam_bans='{"players": [{"NumberOfVACBans": 0, "NumberOfGameBans": 0}]}', faceit_bans=None):
    """The real checks against stand-in sites that send exactly this text."""
    async def go():
        app = web.Application()

        def page(text, status=200):
            async def answer(request):
                return web.Response(text=text, status=status, content_type="text/html")
            return answer
        for path, text, status in (
                ("/csst/{sid}/cstracker", cst, 200), ("/cb/api/bans", cb, cb_status), ("/cb/api/bans/{did}", cb, cb_status),
                ("/steam/ISteamUser/GetPlayerSummaries/v2/",
                 '{"response": {"players": [{"personaname": "P", "communityvisibilitystate": 3}]}}', 200),
                ("/steam/ISteamUser/GetPlayerBans/v1/", steam_bans, 200),
                ("/steam/IPlayerService/GetOwnedGames/v1/",
                 '{"response": {"games": [{"appid": 730, "playtime_forever": 60000}]}}', 200),
                ("/faceit/players", '{"nickname": "p", "player_id": "1"}', 200),
                ("/faceit/players/1/bans", faceit_bans or "", 200)):
            app.router.add_get(path, page(text, status))
        server = TestServer(app)
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        with pytest.MonkeyPatch.context() as patch:
            for name, value in dict(STEAM_API=base + "/steam", STEAM_API_KEY="k", RANK_HELPER_URL="",
                                    FACEIT_API=base + "/faceit", FACEIT_API_KEY="k" if faceit_bans else None,
                                    LEETIFY_API_KEY=None, CSST_API=base + "/csst", CSST_API_KEY="k").items():
                patch.setattr(vs, name, value)
            patch.setattr(crossban_api, "API_URL", base + "/cb")
            patch.setattr(crossban_api, "API_TOKEN", "t")
            try:
                ev = await vs.gather_evidence(SID, vs.Thresholds(premier_min=0))
                vs._merge_part(ev, await vs.crossban_part(SID, "555"))
                return ev
            finally:
                await server.close()
    return asyncio.run(go())


def cst_text(**body):
    return json.dumps({"steamid": SID, **body})


GOOD = cst_text(trust_rating=RATING, telemetry=NUMBERS)


@pytest.mark.parametrize("text", [
    "", "null", "[]", "{}", "<html>busy</html>", '"ok"', cst_text(), cst_text(error="busy"),
    cst_text(trust_rating=None, telemetry=None), cst_text(trust_rating="x", telemetry=NUMBERS),
    cst_text(trust_rating={"score": "n/a"}, telemetry=NUMBERS), cst_text(trust_rating={"score": 900}, telemetry=NUMBERS),
    cst_text(trust_rating=RATING, telemetry="x"), cst_text(trust_rating=RATING, telemetry={"stats": ["x"]}),
    cst_text(trust_rating=RATING, telemetry={"stats": {"vaclive_count": {"value": "?"}}}),
    GOOD.replace(SID, "76561198000000001")])
def test_cstracker_rubbish_is_no_answer(text):
    ev = real_sites(cst=text)
    assert ev.unanswered() == [CST] and ev.trust is None and not ev.vaclive_flags


@pytest.mark.parametrize("text,trust", [
    (GOOD, 92), (cst_text(trust_rating=None, telemetry=NUMBERS), None),
    (cst_text(trust_rating={"score": None}, telemetry={"match_count": 0, "stats": {}}), None),
    (cst_text(telemetry={"match_count": 0}), None), (cst_text(trust_rating=RATING), 92)])
def test_cstracker_real_answer_counts_also_without_a_rating(text, trust):
    ev = real_sites(cst=text)
    assert ev.sources[CST] == "ok" and not ev.unanswered() and ev.trust == trust


def test_a_vac_live_flag_counts_even_in_an_odd_answer():
    ev = real_sites(cst=cst_text(trust_rating={"score": "?"}, telemetry={"stats": {"vaclive_count": {"value": 2}}}))
    assert vs.decide(ev, vs.Thresholds(premier_min=0)).outcome == "deny"


@pytest.mark.parametrize("text,status", [
    ("", 200), ("null", 200), ("{}", 200), ("<html>hello</html>", 200), ('{"bans": []}', 200), ('{"error": "x"}', 200),
    ('["x"]', 200), ('[{"hello": 1}]', 200), ("<html>not found</html>", 404), ('{"detail": "bad id"}', 422), ("", 204)])
def test_crossban_rubbish_is_no_answer(text, status):
    ev = real_sites(cst=GOOD, cb=text, cb_status=status)
    assert ev.unanswered() == [CB] and not ev.crossbans


def test_crossban_real_answers():
    for text, status in (("[]", 200), ('{"detail": "no bans"}', 404)):
        ev = real_sites(cst=GOOD, cb=text, cb_status=status)
        assert ev.sources[CB] == "ok" and not ev.crossbans
        assert vs.decide(ev, vs.Thresholds(premier_min=0)).outcome == "approve"
    ev = real_sites(cst=GOOD, cb='[{"guild_id": 1, "discord_id": 555, "guild_name": "Other", "reason": "x"}, "odd"]')
    assert len(ev.crossbans) == 1


@pytest.mark.parametrize("text", ["{}", "null", '{"players": []}', '{"players": [{"SteamId": "1"}]}',
                                  '{"players": [{"NumberOfVACBans": "x", "NumberOfGameBans": 0}]}'])
def test_steam_without_ban_numbers_goes_to_a_mod(text):
    ev = real_sites(cst=GOOD, steam_bans=text)
    assert ev.vac_bans is None and vs.decide(ev, vs.Thresholds(premier_min=0)).outcome == "review"
    assert "Steam" in vs.cannot_tell(ev, {})


def test_faceit_silent_about_bans_is_said_on_the_report():
    assert real_sites(cst=GOOD, faceit_bans="{}").sources["FACEIT API"].startswith("partly")
    assert real_sites(cst=GOOD, faceit_bans="<html>x</html>").sources["FACEIT API"].startswith("error")
    assert real_sites(cst=GOOD, faceit_bans='{"items": []}').sources["FACEIT API"] == "ok"
    assert real_sites(cst=GOOD, faceit_bans='{"items": [{"reason": "cheating"}]}').other_platform_bans


# what held them up before -> what the sites say now
@pytest.mark.parametrize("reason,fields,sources", [
    ("3 VAC live flag(s) found", dict(vaclive_flags=None), {}),
    ("3 VAC live flag(s) found", dict(vaclive_flags=None), {CST: "not found (CSTracker does not know this player)"}),
    ("The Steam account has 2 VAC or game bans", dict(vac_bans=None, game_bans=None), {}),
    ("Banned on another platform: FACEIT", {}, {"FACEIT API": "partly (FACEIT did not answer about bans)"}),
    ("Banned on another platform: x", {}, {"Leetify API": "error (HTTP 500)"})])
def test_a_ban_that_cannot_be_seen_now_has_not_gone(monkeypatch, reason, fields, sources):
    Sites(monkeypatch)

    async def gather(steam_id, th, **kw):
        ev = person(**sources)
        for name, value in fields.items():
            setattr(ev, name, value)
        return ev
    monkeypatch.setattr(vs, "gather_evidence", gather)
    g, m, cog = ready()
    rec = denied(reasons=[reason])
    before = dict(rec)
    assert asyncio.run(cog.recheck_denied(g))["no_answer"] == ["555"]
    assert "changed nothing" in asyncio.run(cog.recheck(g, "555")) and rec == before


# ---- a warning is only crossed off once Discord has it -----------------------

def broken(g):
    """The review channel refuses everything until it is mended."""
    chan, send = g.chans[11], g.chans[11].send

    async def refuse(*a, **k):
        raise discord.HTTPException(types.SimpleNamespace(status=500, reason="x"), "down")
    chan.send = refuse

    def mend():
        chan.send = send
    return mend


def test_a_warning_discord_did_not_take_is_sent_the_next_time(monkeypatch):
    sites = Sites(monkeypatch, vaclive=2)
    g, m, cog = ready()
    unchecked(cog, g, [1])
    mend = broken(g)
    owed_round(cog, g)
    rec = storage.data["verification"]["records"]["1"]
    assert rec["owed_found"] and "see my message" not in notices(g)[0]
    sites.cst = [DOWN]                      # found already: the site need not answer again
    mend()
    owed_round(cog, g)
    owed_round(cog, g)
    assert len(notices(g)) == 2 and "VAC live" in notices(g)[1] and "see my message" in notices(g)[0]
    assert "owed_found" not in rec


def test_notice_and_last_word_are_not_lost_either(monkeypatch):
    Sites(monkeypatch, cst=[DOWN])
    g, m, cog = ready()
    mend = broken(g)
    unchecked(cog, g, [1])
    rec = storage.data["verification"]["records"]["1"]
    rec["owed_since"] -= 8 * 86400
    owed_round(cog, g)
    assert rec["owed_checks"] == [CST] and not notices(g)
    mend()
    owed_round(cog, g)
    assert "<@1>" in notices(g)[0] and "has not answered for 7 days" in notices(g)[1] and "owed_checks" not in rec


def test_a_waiting_warning_is_dropped_when_staff_decide(monkeypatch):
    Sites(monkeypatch, vaclive=2)
    g, m, cog = ready()
    unchecked(cog, g, [1])
    mend = broken(g)
    owed_round(cog, g)
    storage.data["verification"]["records"]["1"]["status"] = "denied"
    mend()
    owed_round(cog, g)
    assert len(notices(g)) == 1 and "dealt with by staff" in notices(g)[0]


@pytest.mark.parametrize("crash", [False, True])
def test_people_who_always_fail_do_not_hold_up_the_others(monkeypatch, crash):
    Sites(monkeypatch)
    g, m, cog = ready()
    unchecked(cog, g, range(1, 9))
    bad = {f"7656119{uid:010d}" for uid in (1, 2, 3, 4)}

    async def check(session, ev):
        ev.sources[CST] = DOWN if ev.steam_id in bad else "ok"
    monkeypatch.setattr(vs, "check_cstracker_api", check)
    if crash:
        real = vs.ask_again

        async def ask(ev, uid):
            if ev.steam_id in bad:
                raise RuntimeError("odd")
            await real(ev, uid)
        monkeypatch.setattr(vs, "ask_again", ask)
    owed_round(cog, g)
    if not crash:
        owed_round(cog, g)
    recs = storage.data["verification"]["records"]
    assert [u for u in recs if "owed_checks" in recs[u]] == ["1", "2", "3", "4"]


# ---- the bot restarts during a check -----------------------------------------

def test_after_a_restart_the_player_is_told_to_press_again():
    g, m, cog = ready()
    cog.bot = types.SimpleNamespace(guilds=[g])
    rec = denied(status="checking", submitted_at=time.time() - 60)
    old = denied(status="checking", uid="777", submitted_at=1)
    g.members[777] = F.Member(777, g)
    asyncio.run(cog.tell_interrupted())
    asyncio.run(cog.tell_interrupted())
    assert len(m.dms) == 1 and "Start verification" in m.dms[0] and cog.why_cannot_apply(m) is None
    assert rec["status"] == old["status"] == "fix" and not g.members[777].dms


def test_a_check_that_is_running_is_left_alone():
    g, m, cog = ready()
    cog.bot, cog._applying = types.SimpleNamespace(guilds=[g]), {"555"}
    rec = denied(status="checking", submitted_at=time.time())
    asyncio.run(cog.tell_interrupted())
    assert rec["status"] == "checking" and not m.dms
