"""Loads the real cog into a real discord.py bot (no login), checks the slash
commands build, and runs the whole evidence pipeline against a fake copy of
Steam and our rank helper served locally. (4 Nov 2026: cstracker.gg and
csst.at are no longer asked.)"""
import asyncio, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("STEAM_API_KEY", "test-key")
os.environ.setdefault("VERIFY_API_TOKEN", "secret")

import discord
from discord.ext import commands
from aiohttp import web
from aiohttp.test_utils import TestServer, TestClient
import pytest

from cogs import verify_sources as vs

SID_KNOWN = "76561198000009002"   # high Premier rating at the rank helper
SID_NEW = "76561198000000001"     # low season medals, hidden games


def fake_sites():
    app = web.Application()
    async def helper(req):
        if req.query["steamId"] == SID_KNOWN:
            return web.json_response({"ok": True, "premier": 40731, "medals": []})
        return web.json_response({"ok": True, "premier": 3000, "medals": [{"season": 4, "colour": 2}, {"season": 2, "colour": 1}]})
    async def summaries(req):
        return web.json_response({"response": {"players": [{"steamid": req.query["steamids"], "personaname": "P", "communityvisibilitystate": 3}]}})
    async def bans(req):
        return web.json_response({"players": [{"NumberOfVACBans": 0, "NumberOfGameBans": 0}]})
    async def owned(req):
        if req.query["steamid"] == SID_NEW:
            return web.json_response({"response": {}})
        assert req.query["appids_filter[0]"] == "730"
        return web.json_response({"response": {"game_count": 1, "games": [{"appid": 730, "playtime_forever": 60 * 1500}]}})
    app.router.add_get("/helper/v1/profile", helper)
    app.router.add_get("/steam/ISteamUser/GetPlayerSummaries/v2/", summaries)
    app.router.add_get("/steam/ISteamUser/GetPlayerBans/v1/", bans)
    app.router.add_get("/steam/IPlayerService/GetOwnedGames/v1/", owned)
    return app


def test_pipeline_against_fake_sites():
    async def run():
        server = TestServer(fake_sites()); await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        saved = (vs.STEAM_API, vs.STEAM_API_KEY, vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN,
                 vs.FACEIT_API_KEY, vs.LEETIFY_API_KEY)
        vs.STEAM_API, vs.STEAM_API_KEY = base + "/steam", "k"
        vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN = base + "/helper", "pw"
        vs.FACEIT_API_KEY = vs.LEETIFY_API_KEY = None
        try:
            ev = await vs.gather_evidence(SID_KNOWN, vs.Thresholds())
            d = vs.decide(ev, vs.Thresholds())
            assert ev.premier_best == 40731 and ev.hours == 1500
            assert "cstracker.gg" not in ev.sources and "csst.at" not in ev.sources
            assert d.outcome == "approve", d

            ev2 = await vs.gather_evidence(SID_NEW, vs.Thresholds())
            d2 = vs.decide(ev2, vs.Thresholds())
            assert ev2.season_medals == {"4": 2, "2": 1}
            assert ev2.game_details_public is False
            assert d2.outcome == "fix", d2   # hidden game details beats review
        finally:
            (vs.STEAM_API, vs.STEAM_API_KEY, vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN,
             vs.FACEIT_API_KEY, vs.LEETIFY_API_KEY) = saved
            await server.close()
    asyncio.run(run())


def test_cog_loads_and_commands_build():
    async def run():
        import storage
        import tempfile
        storage.DATA_FILE = os.path.join(tempfile.gettempdir(), "cs_verify_test_data.json")
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        import webapp
        from cogs import verification, verify_forms
        from shared import cs
        await verification.setup_cog(bot)
        bot.tree.add_command(cs)
        payload = cs.to_dict(bot.tree)
        verify = next(o for o in payload["options"] if o["name"] == "verify")
        names = sorted(o["name"] for o in verify["options"])
        assert names == sorted(["setup", "panel", "settings", "check", "approve", "deny", "recheck", "recheckall", "status", "pending", "reset", "grandfather", "autosetup", "unlock", "apitoken", "codes", "sendcode", "public", "unchecked"]), names
        for o in verify["options"]:
            assert len(o["description"]) <= 100, o["name"]
        # modal labels must be <= 45 characters
        for item in verify_forms.ApplyModal(None).children:
            assert len(item.label) <= 45, item.label
        # launcher status route
        storage.data["verification"]["records"]["42"] = {"status": "approved", "steam_id": SID_KNOWN}
        client = TestClient(TestServer(webapp.get_app())); await client.start_server()
        try:
            r = await client.get("/v1/verify/status", params={"steamId": SID_KNOWN})
            assert r.status == 401
            h = {"Authorization": "Bearer secret"}
            r = await client.get("/v1/verify/status", params={"steamId": SID_KNOWN}, headers=h)
            assert (await r.json()) == {"ok": True, "approved": True, "status": "approved", "discordId": "42"}
            r = await client.get("/v1/verify/status", params={"steamId": SID_NEW}, headers=h)
            assert (await r.json())["status"] == "not_applied"
        finally:
            await client.close()
        await bot.close()
    asyncio.run(run())
