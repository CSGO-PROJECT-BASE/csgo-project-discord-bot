"""Invite codes on approval (28 Sep 2026): the bot asks the launcher backend
for a code, tells players who already have an account to just sign in, and
tells staff exactly who still needs a code whenever it can't get one."""
import asyncio

from cogs import verification as V, verify_invites
import storage
from test_flow import setup, Member


STEAM = "76561198000000009"


def approved_rec():
    return storage.data["verification"]["records"].setdefault(
        "555", {"steam_id": STEAM, "steam_name": "Tester", "answers": {}, "submitted_at": 1})


def staff_notes(g):
    return [m.content for m, _ in g.chans[11].sent]


def test_no_invite_url_tells_staff(monkeypatch):
    monkeypatch.setattr(verify_invites, "INVITE_API_URL", None)
    async def run():
        g, m, cog = setup()
        rec = approved_rec()
        await cog.approve(g, "555", Member(1, g))
        assert rec["invite"] == "needed"
        assert "on its way" in m.dms[-1]
        note = staff_notes(g)[-1]
        assert "Invite code needed" in note and STEAM in note and "INVITE_API_URL" in note
    asyncio.run(run())


def test_code_is_sent_and_staff_left_alone():
    async def run():
        g, m, cog = setup()
        rec = approved_rec()
        async def fake(member, r): return {"code": "ABCD-EFGH-JKLM"}
        cog.fetch_invite = fake
        await cog.approve(g, "555", Member(1, g))
        assert rec["invite"] == "sent"
        assert "ABCD-EFGH-JKLM" in m.dms[-1] and "on its way" not in m.dms[-1]
        assert not any("Invite code" in n for n in staff_notes(g))
    asyncio.run(run())


def test_existing_player_needs_no_code():
    async def run():
        g, m, cog = setup()
        rec = approved_rec()
        async def fake(member, r): return {"already": True}
        cog.fetch_invite = fake
        await cog.approve(g, "555", Member(1, g))
        assert rec["invite"] == "not_needed"
        assert "don't need an invite code" in m.dms[-1] and "on its way" not in m.dms[-1]
        assert not any("Invite code" in n for n in staff_notes(g))
    asyncio.run(run())


def test_no_steam_account_on_file():
    async def run():
        g, m, cog = setup()
        storage.data["verification"]["records"]["555"] = {"answers": {}}
        await cog.approve(g, "555", Member(1, g))
        assert "no Steam account on file" in staff_notes(g)[-1]
        assert "on its way" not in m.dms[-1]
    asyncio.run(run())


class FakeResp:
    def __init__(self, status, payload): self.status = status; self.payload = payload
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def json(self, content_type=None):
        if isinstance(self.payload, Exception): raise self.payload
        return self.payload


class FakeSession:
    closed = False
    def __init__(self, status=200, payload=None, boom=False):
        self.status, self.payload, self.boom, self.calls = status, payload, boom, []
    def post(self, url, json=None, headers=None):
        self.calls.append((url, json, headers))
        if self.boom: raise OSError("refused")
        return FakeResp(self.status, self.payload)


def fetch_with(monkeypatch, session):
    monkeypatch.setattr(verify_invites, "INVITE_API_URL", "http://host:3100/v1/invites/for-player")
    monkeypatch.setattr(verify_invites, "INVITE_API_TOKEN", "pw")
    g, m, cog = setup()
    cog._http = session
    return asyncio.run(cog.fetch_invite(m, approved_rec()))


def test_fetch_code(monkeypatch):
    s = FakeSession(200, {"ok": True, "code": "WXYZ-2345-6789", "reused": False})
    assert fetch_with(monkeypatch, s) == {"code": "WXYZ-2345-6789"}
    url, body, headers = s.calls[0]
    assert body["steamId"] == STEAM and body["discordId"] == "555"
    assert headers["Authorization"] == "Bearer pw"


def test_fetch_already_player(monkeypatch):
    assert fetch_with(monkeypatch, FakeSession(200, {"ok": True, "alreadyPlayer": True})) == {"already": True}


def test_fetch_errors_are_plain(monkeypatch):
    assert "password" in fetch_with(monkeypatch, FakeSession(401, {"ok": False}))["error"]
    assert "update CsgoProjectHost.exe" in fetch_with(monkeypatch, FakeSession(404, ValueError("html")))["error"]
    assert "didn't answer" in fetch_with(monkeypatch, FakeSession(boom=True))["error"]
    assert "Invite lookup failed" in fetch_with(monkeypatch, FakeSession(503, {"ok": False, "error": "Invite lookup failed: x"}))["error"]


def test_sendcode_retry():
    async def run():
        g, m, cog = setup()
        rec = approved_rec()
        rec.update(status="approved", invite="needed")
        async def fake(member, r): return {"code": "QQQQ-2345-6789"}
        cog.fetch_invite = fake
        out = await cog.send_code(m)
        assert out.startswith("Sent") and rec["invite"] == "sent" and "QQQQ-2345-6789" in m.dms[-1]
        rec["status"] = "review"
        assert "isn't approved" in await cog.send_code(m)
    asyncio.run(run())
