"""17 Oct 2026. Tests for CrossBan, the ban list shared between servers:
crossban_api.py against a stand-in CrossBan site that follows the site's own
openapi.json (numbers for IDs, 409 on a second ban, 429 when too fast), the
Discord side in cogs/crossban.py with stand-in servers, and the join check in
cogs/verify_sources.py."""
import asyncio
import itertools
import os
import sys
import types
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from aiohttp import web

import crossban_api as api
import shared
import storage
from cogs import crossban as C
from cogs import verify_sources as vs

TOKEN = "test-crossban-token"
OUR_GUILD = 555
_ids = itertools.count(700000000000000000)


# ---- a stand-in CrossBan site ------------------------------------------------

class FakeSite:
    def __init__(self):
        self.bans = []          # BanOut dicts
        self.calls = []
        self.too_fast_once = False
        self.down = False

    def app(self):
        app = web.Application()
        app.router.add_get("/api/bans/{discord_id}", self.by_discord)
        app.router.add_get("/api/bans", self.by_steam)
        app.router.add_post("/api/bans", self.add)
        app.router.add_patch("/api/bans/{discord_id}", self.patch)
        app.router.add_delete("/api/bans/{discord_id}", self.delete)
        return app

    def _gate(self, request):
        self.calls.append((request.method, request.path_qs))
        if self.down:
            return web.json_response({"detail": "boom"}, status=500)
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.json_response({"detail": "invalid api token"}, status=401)
        if self.too_fast_once:
            self.too_fast_once = False
            return web.json_response({"detail": "slow down"}, status=429, headers={"Retry-After": "0"})
        return None

    async def by_discord(self, request):
        if (r := self._gate(request)) is not None:
            return r
        did = int(request.match_info["discord_id"])
        return web.json_response([b for b in self.bans if b["discord_id"] == did])

    async def by_steam(self, request):
        if (r := self._gate(request)) is not None:
            return r
        sid = request.query.get("steam_id", "")
        if not sid.isdigit():
            return web.json_response({"detail": [{"loc": ["query", "steam_id"], "msg": "bad", "type": "x"}]},
                                     status=422)
        return web.json_response([b for b in self.bans if int(sid) in (b["steam_ids"] or [])])

    async def add(self, request):
        if (r := self._gate(request)) is not None:
            return r
        body = await request.json()
        assert isinstance(body["discord_id"], int)
        assert body["moderator_id"] is None or isinstance(body["moderator_id"], int)
        assert body["steam_ids"] is None or all(isinstance(s, int) for s in body["steam_ids"])
        if any(b["discord_id"] == body["discord_id"] and b["guild_id"] == OUR_GUILD for b in self.bans):
            return web.json_response({"detail": "already banned"}, status=409)
        ban = {"guild_id": OUR_GUILD, "guild_name": "CS:GO Project", "discord_id": body["discord_id"],
               "reason": body.get("reason"), "moderator_id": body.get("moderator_id"),
               "steam_ids": body.get("steam_ids"), "banned_at": "2026-10-17T15:00:00"}
        self.bans.append(ban)
        return web.json_response(ban, status=201)

    async def patch(self, request):
        if (r := self._gate(request)) is not None:
            return r
        did = int(request.match_info["discord_id"])
        for b in self.bans:
            if b["discord_id"] == did and b["guild_id"] == OUR_GUILD:
                b["steam_ids"] = (await request.json()).get("steam_ids")
                return web.json_response(b)
        return web.json_response({"detail": "not found"}, status=404)

    async def delete(self, request):
        if (r := self._gate(request)) is not None:
            return r
        did = int(request.match_info["discord_id"])
        before = len(self.bans)
        self.bans = [b for b in self.bans if not (b["discord_id"] == did and b["guild_id"] == OUR_GUILD)]
        if len(self.bans) == before:
            return web.json_response({"detail": "not found"}, status=404)
        return web.Response(status=204)


def other_ban(discord_id, steam=None, guild="Other Server", reason="cheating"):
    return {"guild_id": 999, "guild_name": guild, "discord_id": discord_id, "reason": reason,
            "moderator_id": None, "steam_ids": steam, "banned_at": "2026-05-01T12:00:00"}


def with_site(test):
    """Run test(site) with the stand-in site live on a local port."""
    async def runner(monkeypatch):
        site = FakeSite()
        runner_ = web.AppRunner(site.app())
        await runner_.setup()
        tcp = web.TCPSite(runner_, "127.0.0.1", 0)
        await tcp.start()
        port = runner_.addresses[0][1]
        monkeypatch.setattr(api, "API_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setattr(api, "API_TOKEN", TOKEN)
        try:
            await test(site)
        finally:
            await runner_.cleanup()
    return runner


@pytest.fixture(autouse=True)
def fresh_data(monkeypatch):
    storage.data.setdefault("crossban", {})
    keep = dict(storage.data["crossban"])
    storage.data["crossban"] = {"share_bans": True, "check_on_join": True, "alert_channel_id": None,
                                "verify_action": "review", "shared": {}, "unsent": [], "last_sweep": {}}
    monkeypatch.setattr(storage, "save_data", lambda d: None)
    monkeypatch.setattr(C, "save_data", lambda d: None)
    monkeypatch.setattr(C, "AUDIT_LOG_WAIT_SECONDS", 0)
    yield
    storage.data["crossban"] = keep


# ---- crossban_api ----------------------------------------------------------------

def test_api_add_lookup_patch_remove(monkeypatch):
    async def test(site):
        uid = next(_ids)
        assert await api.add_ban(uid, reason="aimbot", moderator_id=str(next(_ids)), steam_ids=["76561198000000001"]) == "added"
        # a second ban for the same person only brings the Steam accounts up to date
        assert await api.add_ban(uid, reason="aimbot", steam_ids=["76561198000000001", "76561198000000002"]) == "updated"
        assert await api.add_ban(uid, reason="aimbot") == "already"
        site.bans.append(other_ban(uid, steam=[76561198000000002], reason="spinbot"))
        found = await api.lookup(uid, ["76561198000000002", "76561198000000002"])
        assert len(found) == 2   # ours and the other server's, each once
        mine = next(b for b in found if b["guild_id"] == OUR_GUILD)
        assert set(mine["matched_by"]) == {"Discord account", "Steam account 76561198000000002"}
        assert len(api.other_servers(found, OUR_GUILD)) == 1
        assert await api.remove_ban(uid) == "removed"
        assert await api.remove_ban(uid) == "not there"
        assert await api.bans_for_steam("not-a-number") == []
    asyncio.run(with_site(test)(monkeypatch))


def test_api_waits_when_too_fast_and_explains_a_bad_token(monkeypatch):
    async def test(site):
        site.too_fast_once = True
        assert await api.bans_for_discord(123) == []
        assert [c for c in site.calls if c[0] == "GET"].__len__() == 2
        monkeypatch.setattr(api, "API_TOKEN", "wrong")
        with pytest.raises(api.CrossbanError) as caught:
            await api.test_connection()
        assert caught.value.status == 401
        assert "token is wrong" in api.explain(caught.value)
    asyncio.run(with_site(test)(monkeypatch))


def test_api_not_set_up_and_unreachable(monkeypatch):
    monkeypatch.setattr(api, "API_TOKEN", "")
    assert not api.is_set_up()
    with pytest.raises(api.CrossbanError):
        asyncio.run(api.bans_for_discord(1))
    monkeypatch.setattr(api, "API_TOKEN", TOKEN)
    monkeypatch.setattr(api, "API_URL", "http://127.0.0.1:9")   # nothing listens there
    with pytest.raises(api.CrossbanError) as caught:
        asyncio.run(api.bans_for_discord(1))
    assert caught.value.status == 0


def test_describe_line():
    line = api.describe(dict(other_ban(1), matched_by=["Discord account"]), OUR_GUILD)
    assert "**Other Server**: cheating (01 May 2026, found by Discord account)" == line
    assert "(this server)" in api.describe({"guild_id": OUR_GUILD, "guild_name": "CS"}, OUR_GUILD)


# ---- the join check in verification ------------------------------------------------

def clean_ev(**kw):
    ev = vs.Evidence(steam_id="76561198000000009", profile_public=True, game_details_public=True,
                     hours=900.0, vac_bans=0, game_bans=0, premier_best=20000, premier_best_source="x",
                     vaclive_flags=0, trust=95.0, trust_source="x")
    for k, v in kw.items():
        setattr(ev, k, v)
    return ev


def test_decide_crossban_review_or_deny():
    th = vs.Thresholds()
    ev = clean_ev()
    ev.sources["CrossBan"] = "ok"
    d = vs.decide(ev, th)
    assert d.outcome == "approve" and "Not on CrossBan." in d.passed

    ev = clean_ev(crossbans=[other_ban(1, reason="wallhack")])
    d = vs.decide(ev, th)
    assert d.outcome == "review"
    assert any("CrossBan" in r and "wallhack" in r for r in d.review)

    th.crossban_deny = True
    d = vs.decide(ev, th)
    assert d.outcome == "deny"
    # the player reads this, so other servers' reasons stay out of it
    assert any("CrossBan" in r for r in d.deny) and not any("wallhack" in r for r in d.deny)


def test_crossban_part_finds_by_discord_and_steam(monkeypatch):
    async def test(site):
        site.bans.append(other_ban(42, steam=[76561198000000009]))
        part = await vs.crossban_part("76561198000000009", "42")
        assert part.sources["CrossBan"] == "ok" and len(part.crossbans) == 1
        ev = vs.Evidence(steam_id="76561198000000009")
        vs._merge_part(ev, part)
        assert ev.crossbans and ev.sources["CrossBan"] == "ok"
        site.down = True
        part = await vs.crossban_part("76561198000000009", "42")
        assert part.sources["CrossBan"].startswith("error") and part.crossbans == []
    asyncio.run(with_site(test)(monkeypatch))


def test_crossban_part_not_set_up(monkeypatch):
    monkeypatch.setattr(api, "API_TOKEN", "")
    part = asyncio.run(vs.crossban_part("76561198000000009", "42"))
    assert part.sources["CrossBan"] == "not set up"


# ---- the Discord side ----------------------------------------------------------------

class User:
    def __init__(self, name="cheater", bot=False):
        self.id = next(_ids); self.name = name; self.bot = bot; self.mention = f"<@{self.id}>"
        self.display_avatar = types.SimpleNamespace(url="https://x/a.png")
    def __str__(self): return self.name


class Chan:
    def __init__(self):
        self.id = next(_ids); self.mention = f"<#{self.id}>"; self.sent = []
    async def send(self, content=None, **kw):
        self.sent.append(types.SimpleNamespace(content=content, **kw))


class Guild:
    def __init__(self, members=(), audit=None):
        self.id = OUR_GUILD; self.members = list(members); self.chunked = True
        self.alerts = Chan(); self._audit = audit or []
    def get_channel(self, cid):
        return self.alerts if cid == self.alerts.id else None
    def audit_logs(self, **kw):
        entries = self._audit
        async def gen():
            for e in entries:
                yield e
        return gen()


class Bot:
    def __init__(self, guild):
        self.user = User("bot", bot=True); self._guild = guild
    def get_guild(self, gid):
        return self._guild if gid == self._guild.id else None
    async def fetch_user(self, uid):
        u = User(f"user{uid}"); u.id = uid
        return u


def setup(members=(), audit=None):
    g = Guild(members, audit)
    storage.data["crossban"]["alert_channel_id"] = g.alerts.id
    return g, C.CrossBan(Bot(g))


def test_ban_is_shared_with_reason_and_steam(monkeypatch):
    async def test(site):
        u = User()
        storage.data["players"][str(u.id)] = {"steam_id": "76561198000000077"}
        g, cog = setup()
        shared.note_ban(u.id, reason="aimbot in match 12", moderator_id=next(_ids))
        await cog.on_member_ban(g, u)
        ban = next(b for b in site.bans if b["discord_id"] == u.id)
        assert ban["reason"] == "aimbot in match 12" and ban["steam_ids"] == [76561198000000077]
        assert str(u.id) in C.shared_bans()
        # unbanning takes our ban off again
        await cog.on_member_unban(g, u)
        assert not any(b["discord_id"] == u.id for b in site.bans)
        assert str(u.id) not in C.shared_bans()
        storage.data["players"].pop(str(u.id), None)
    asyncio.run(with_site(test)(monkeypatch))


def test_right_click_ban_reads_the_audit_log(monkeypatch):
    async def test(site):
        u = User()
        mod = User("mod")
        entry = types.SimpleNamespace(target=u, user=mod, reason="walling",
                                      created_at=datetime.now(timezone.utc))
        g, cog = setup(audit=[entry])
        await cog.on_member_ban(g, u)
        ban = next(b for b in site.bans if b["discord_id"] == u.id)
        assert ban["reason"] == "walling" and ban["moderator_id"] == mod.id
    asyncio.run(with_site(test)(monkeypatch))


def test_not_shared_trap_channel_staff_choice_or_switched_off(monkeypatch):
    async def test(site):
        g, cog = setup()
        hacked = User()
        shared.note_ban(hacked.id, share=False)          # what honeypot.py does
        await cog.on_member_ban(g, hacked)
        trap = User()
        entry = types.SimpleNamespace(target=trap, user=User("bot"), created_at=datetime.now(timezone.utc),
                                      reason="Posted in the trap channel (looks like a hacked account). Mode: ban")
        g._audit = [entry]
        await cog.on_member_ban(g, trap)                 # no note, but the reason says trap
        storage.data["crossban"]["share_bans"] = False
        await cog.on_member_ban(g, User())
        assert not [c for c in site.calls if c[0] == "POST"]
    asyncio.run(with_site(test)(monkeypatch))


def test_kept_when_crossban_is_down_and_sent_later(monkeypatch):
    async def test(site):
        u = User()
        g, cog = setup()
        site.down = True
        shared.note_ban(u.id, reason="spinbot")
        await cog.on_member_ban(g, u)
        assert len(C.unsent()) == 1 and "could not be reached" not in C.unsent()[0]["last_error"]
        assert any("keep trying" in (m.content or "") for m in g.alerts.sent)
        assert await cog.retry_due() == 0                # still down
        site.down = False
        assert await cog.retry_due() == 1
        assert C.unsent() == [] and any(b["discord_id"] == u.id for b in site.bans)
    asyncio.run(with_site(test)(monkeypatch))


def test_unban_before_it_was_sent_drops_it(monkeypatch):
    async def test(site):
        u = User()
        g, cog = setup()
        site.down = True
        shared.note_ban(u.id, reason="x")
        await cog.on_member_ban(g, u)
        site.down = False
        await cog.on_member_unban(g, u)
        assert C.unsent() == [] and not [c for c in site.calls if c[0] == "DELETE"]
    asyncio.run(with_site(test)(monkeypatch))


def test_join_alert_only_for_other_servers(monkeypatch):
    async def test(site):
        bad, ok = User("bad"), User("ok")
        site.bans.append(other_ban(bad.id))
        g, cog = setup()
        bad.guild = ok.guild = g
        await cog.on_member_join(ok)
        assert g.alerts.sent == []
        await cog.on_member_join(bad)
        assert len(g.alerts.sent) == 1 and "Other Server" in str(g.alerts.sent[0].embed.to_dict())
    asyncio.run(with_site(test)(monkeypatch))


def test_sweep_finds_members_on_the_list(monkeypatch):
    async def test(site):
        members = [User(f"m{i}") for i in range(9)] + [User("a bot", bot=True)]
        site.bans.append(other_ban(members[3].id))
        storage.data["players"][str(members[6].id)] = {"steam_id": "76561198000000066"}
        site.bans.append(other_ban(next(_ids), steam=[76561198000000066], guild="Third Server"))
        g, cog = setup(members)
        seen = []
        async def progress(done, total, found): seen.append((done, total))
        flagged, failed, looked_at = await cog.sweep(g, progress)
        assert looked_at == 9 and failed == []
        assert {m.id for m, _ in flagged} == {members[3].id, members[6].id}
        storage.data["players"].pop(str(members[6].id), None)
    asyncio.run(with_site(test)(monkeypatch))


def test_sweep_stops_on_a_bad_token(monkeypatch):
    async def test(site):
        g, cog = setup([User() for _ in range(20)])
        monkeypatch.setattr(api, "API_TOKEN", "wrong")
        flagged, failed, looked_at = await cog.sweep(g)
        assert flagged == [] and failed and failed[0][1].status == 401
        assert len(site.calls) < 20
    asyncio.run(with_site(test)(monkeypatch))


def test_bans_embed_fits_discord_limits():
    bans = [other_ban(i, reason="x" * 500, guild=f"Server {i}") for i in range(40)]
    e = C.bans_embed("t", "someone", bans, OUR_GUILD)
    assert len(e) <= 6000
    for f in e.fields:
        assert len(f.value) <= 1024
