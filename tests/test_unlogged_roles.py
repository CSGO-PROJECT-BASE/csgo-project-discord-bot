"""1 Oct 2026. Two faults seen on the live server:

  1. Steam hours only counted app 730. A player with 174 hours on the separate
     "Counter-Strike:Global Offensive" app (4465480) was told he had 4.
  2. A new member held Verified with nothing in the log and no invite code.
     Running autosetup or grandfather again handed Verified to everyone who
     didn't have it, including people who joined after the switch-over and
     had never been checked.
"""
import asyncio, datetime, types

from aiohttp import web
from aiohttp.test_utils import TestServer

import storage
from cogs import verification as V, verify_common
from cogs import verify_sources as vs
from tests import test_autosetup as A
from tests import test_flow as F

SID = "76561198000000088"


def steam_hours(games, owned_status=200):
    seen = {}

    async def go():
        app = web.Application()

        async def summaries(req):
            return web.json_response({"response": {"players": [{"personaname": "P", "communityvisibilitystate": 3}]}})

        async def bans(req):
            return web.json_response({"players": [{"NumberOfVACBans": 0, "NumberOfGameBans": 0}]})

        async def owned(req):
            seen.update(req.query)
            if owned_status != 200:
                return web.Response(status=owned_status, text="busy")
            return web.json_response({"response": {"games": games}})

        app.router.add_get("/steam/ISteamUser/GetPlayerSummaries/v2/", summaries)
        app.router.add_get("/steam/ISteamUser/GetPlayerBans/v1/", bans)
        app.router.add_get("/steam/IPlayerService/GetOwnedGames/v1/", owned)
        server = TestServer(app)
        await server.start_server()
        saved = (vs.STEAM_API, vs.STEAM_API_KEY)
        vs.STEAM_API, vs.STEAM_API_KEY = str(server.make_url("")).rstrip("/") + "/steam", "k"
        try:
            import aiohttp
            ev = vs.Evidence(steam_id=SID)
            async with aiohttp.ClientSession() as session:
                await vs.check_steam(session, ev)
            return ev
        finally:
            vs.STEAM_API, vs.STEAM_API_KEY = saved
            await server.close()

    return asyncio.run(go()), seen


def test_hours_on_the_separate_csgo_app_are_added():
    ev, seen = steam_hours([{"appid": 730, "playtime_forever": 264},
                            {"appid": 4465480, "playtime_forever": 174 * 60}])
    assert seen["appids_filter[0]"] == "730" and seen["appids_filter[1]"] == "4465480"
    assert ev.hours == 178.4 and ev.hours_cs2 == 4.4 and ev.hours_csgo == 174.0
    d = vs.decide(ev, vs.Thresholds())
    assert not any("hours in CS2" in r for r in d.deny), d.deny
    assert any("178 hours played" in p for p in d.passed), d.passed


def test_hours_only_on_csgo_app_and_other_games_ignored():
    ev, _ = steam_hours([{"appid": 4465480, "playtime_forever": 120 * 60}, {"appid": 570, "playtime_forever": 9999}])
    assert ev.hours == 120.0 and ev.game_details_public is True


def test_a_steam_error_about_playtime_is_not_called_private():
    # 7 Oct 2026: Steam answering "busy" used to tell the player their game
    # details were private.
    ev, _ = steam_hours([], owned_status=503)
    assert ev.hours is None and ev.game_details_public is None
    assert ev.sources["Steam"].startswith("partly")
    d = vs.decide(ev, vs.Thresholds())
    assert not d.fix and any("hours" in r for r in d.review), (d.fix, d.review)


def test_no_hours_on_either_is_still_treated_as_hidden():
    ev, _ = steam_hours([{"appid": 730, "playtime_forever": 0}])
    assert ev.hours is None and ev.game_details_public is False


def test_hours_breakdown_survives_the_merge_and_shows_in_the_report():
    part = vs.Evidence(steam_id=SID, hours=178.4, hours_cs2=4.4, hours_csgo=174.0, profile_public=True,
                       vac_bans=0, game_bans=0)
    ev = vs.Evidence(steam_id=SID)
    vs._merge_part(ev, part)
    assert ev.hours_csgo == 174.0
    embed = V.evidence_embed(ev, vs.decide(ev, vs.Thresholds()), None, "t")
    steam = next(f.value for f in embed.fields if f.name == "Steam")
    assert "178 hours (4 in CS2, 174 in the CS:GO app)" in steam, steam


# ---- Verified without a check ------------------------------------------------

def _day(n):
    return datetime.datetime(2026, 9, n, tzinfo=datetime.timezone.utc)


def _fresh_server():
    storage.data["verification"]["config"].update(
        panel_channel_id=None, review_channel_id=None, log_channel_id=None, staff_category_id=None,
        verified_role_id=None, awaiting_role_id=None, reviewer_role_id=None, panel_message_id=None,
        switched_over_at=None, public_invite=None, public_channel_ids=[], private_channel_ids=[])
    storage.data["verification"]["lock_backup"] = {}
    storage.data["verification"]["records"].clear()
    g = A.Guild()
    for m in g.members:
        m.joined_at = _day(1)
        m.guild_permissions = types.SimpleNamespace(administrator=False)
    storage.data["config"]["staff_role_id"] = g.staff.id
    V.asyncio.sleep = A._nosleep
    return g


def _newcomer(g, day=29):
    m = A.Member(g)
    m.joined_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    m.guild_permissions = types.SimpleNamespace(administrator=False)
    g.members.append(m)
    return m


def test_second_autosetup_leaves_unchecked_newcomers_alone():
    async def run():
        g = _fresh_server()
        cog = V.Verification(bot=None)
        admin = A.Member(g)
        await cog._run_autosetup(g, admin)
        c = storage.data["verification"]["config"]
        verified = g.get_role(c["verified_role_id"])
        assert c["switched_over_at"]
        assert all(verified in m.roles for m in g.members if not m.bot)

        new = _newcomer(g)
        old_without = A.Member(g); old_without.joined_at = _day(2); g.members.append(old_without)
        await cog._run_autosetup(g, admin)
        assert verified not in new.roles                 # must press Start verification
        assert verified in old_without.roles             # was here before: topped up
        review = g.get_channel(c["review_channel_id"])
        assert any("1 newer members who haven't verified are left alone" in s for s in review.sent), review.sent
    asyncio.run(run())


def test_server_switched_over_before_this_fix_uses_the_verify_channel_date():
    async def run():
        g = _fresh_server()
        cog = V.Verification(bot=None)
        await cog._run_autosetup(g, A.Member(g))
        c = storage.data["verification"]["config"]
        c["switched_over_at"] = None                     # as on the live server today
        g.get_channel(c["panel_channel_id"]).created_at = _day(28)
        verified = g.get_role(c["verified_role_id"])
        new = A.Member(g); new.joined_at = _day(30); g.members.append(new)
        todo, left_out = cog._members_to_grandfather(g, verified)
        assert todo == [] and left_out == 1
    asyncio.run(run())


def test_unchecked_lists_and_removes_only_newcomers_without_an_application():
    async def run():
        g = _fresh_server()
        cog = V.Verification(bot=None)
        await cog._run_autosetup(g, A.Member(g))
        c = storage.data["verification"]["config"]
        verified = g.get_role(c["verified_role_id"])
        stray, passed = _newcomer(g), _newcomer(g)
        for m in (stray, passed):
            m.roles.append(verified)
            m.display_avatar = types.SimpleNamespace(url="x")
        async def remove_roles(r, reason=None, m=stray): m.roles.remove(r)
        stray.remove_roles = remove_roles
        storage.data["verification"]["records"][str(passed.id)] = {"status": "approved"}
        saved = storage.is_moderator
        verify_common.is_moderator = lambda guild, member: False
        try:
            assert cog._unchecked_members(g) == [stray]
            who = A._FakeInteraction(g); who.user = types.SimpleNamespace(mention="@mod")
            await V.Verification.unchecked.callback(cog, who, False)
            assert "1 member(s) have Verified but were never checked" in who.out[0]
            assert verified in stray.roles
            await V.Verification.unchecked.callback(cog, who, True)
            assert verified not in stray.roles and verified in passed.roles
            log = g.get_channel(c["log_channel_id"])
            assert any("took Verified off 1 member" in s for s in log.sent), log.sent
        finally:
            verify_common.is_moderator = saved
    asyncio.run(run())


# ---- the log never stays silent ------------------------------------------------

def test_a_report_discord_refuses_becomes_one_line():
    async def run():
        g, m, cog = F.setup()
        g.chans[12] = F.Chan()
        storage.data["verification"]["config"]["log_channel_id"] = 12
        real = g.chans[12].send
        async def picky(content=None, embed=None, **kw):
            if embed is not None:
                raise V.discord.HTTPException(types.SimpleNamespace(status=400, reason="bad"), "embed too big")
            return await real(content, **kw)
        g.chans[12].send = picky
        ev = F.ev_with()
        await cog.log(g, m, ev, vs.decide(ev, vs.Thresholds()), {})
        lines = [msg.content for msg, _ in g.chans[12].sent]
        assert len(lines) == 1 and "Automatic result: Approved" in lines[0] and "<@555>" in lines[0], lines
        storage.data["verification"]["config"]["log_channel_id"] = None
    asyncio.run(run())


def test_log_title_has_the_server_name_and_the_username():
    async def run():
        g, m, cog = F.setup()
        g.chans[12] = F.Chan()
        storage.data["verification"]["config"]["log_channel_id"] = 12
        ev = F.ev_with()
        await cog.log(g, m, ev, vs.decide(ev, vs.Thresholds()), {})
        assert g.chans[12].sent[0][0].embeds[0].title == "Verification: m555 (member555)"
        storage.data["verification"]["config"]["log_channel_id"] = None
    asyncio.run(run())


def test_coming_back_is_logged():
    async def run():
        g, m, cog = F.setup()
        g.chans[12] = F.Chan()
        storage.data["verification"]["config"]["log_channel_id"] = 12
        storage.data["verification"]["records"]["555"] = {"status": "approved", "invite": "sent"}
        await cog.on_member_join(m)
        assert g.roles[1] in m.roles
        lines = [msg.content for msg, _ in g.chans[12].sent]
        assert len(lines) == 1 and "came back" in lines[0] and "Invite code: sent" in lines[0], lines
        storage.data["verification"]["config"]["log_channel_id"] = None
    asyncio.run(run())


def test_a_check_that_breaks_tells_staff():
    async def run():
        g, m, cog = F.setup()
        async def boom(*a, **k): raise RuntimeError("kaput")
        cog.run_checks = boom
        async def resolve(text): return "76561198000000009", None
        saved = V.resolve_steam_input
        V.resolve_steam_input = resolve
        class R:
            async def defer(self, **k): pass
        inter = types.SimpleNamespace(user=m, guild=g, response=R(), followup=None)
        try:
            try:
                await cog.process_application(inter, {"steam": "x", "faceit": "", "found": "", "hopes": ""})
                raise AssertionError("should have raised")
            except RuntimeError:
                pass
        finally:
            V.resolve_steam_input = saved
        notes = [msg.content for msg, _ in g.chans[11].sent]
        assert len(notes) == 1 and "Verification broke" in notes[0] and "kaput" in notes[0], notes
    asyncio.run(run())
