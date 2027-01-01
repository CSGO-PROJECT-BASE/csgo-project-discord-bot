"""4 Oct 2026: a player pasted OUR bot's Steam link into the form (the one
shown in "add our Steam account as a friend"), so the bot checked its own
account and denied them. The form refuses that link now, and everyone the
bot turned down is checked again once."""
import asyncio, os, sys
import types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cogs import verification as V, verify_recheck
from cogs import verify_sources as vs
import storage
from test_flow import setup, ev_with

OURS = "76561198000009004"
THEIRS = "76561198000009005"


class Interaction:
    def __init__(self, guild, member):
        self.guild = guild; self.user = member; self.said = []
        self.response = types.SimpleNamespace(defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._send)
    async def _defer(self, **kw): pass
    async def _send(self, text=None, **kw): self.said.append(text)


def patch(monkeypatch, checked):
    monkeypatch.setattr(verify_recheck, "RECHECK_GAP_SECONDS", 0)
    monkeypatch.setenv("RANK_HELPER_STEAM_ID", OURS)
    async def resolve(raw):
        if "your-helper-account" in raw or OURS in raw: return OURS, "CS:GO Project Bot"
        return THEIRS, "ellis"
    monkeypatch.setattr(V, "resolve_steam_input", resolve)
    monkeypatch.setattr(verify_recheck, "resolve_steam_input", resolve)
    async def gather(steam_id, th):
        checked.append(steam_id)
        return ev_with(steam_id=steam_id)
    monkeypatch.setattr(vs, "gather_evidence", gather)


def test_form_refuses_our_own_link(monkeypatch):
    checked = []
    patch(monkeypatch, checked)
    async def run():
        g, m, cog = setup()
        i = Interaction(g, m)
        await cog.process_application(i, {"steam": "https://steamcommunity.com/id/your-helper-account/", "faceit": "na", "found": "x", "hopes": "y"})
        assert "our bot's Steam account" in i.said[-1]
        assert checked == [] and "555" not in storage.data["verification"]["records"]
        assert cog.why_cannot_apply(m) is None  # no wait
    asyncio.run(run())


def test_our_link_after_a_first_try_checks_their_own_account(monkeypatch):
    checked = []
    patch(monkeypatch, checked)
    async def run():
        g, m, cog = setup()
        async def fake(member, r): return {"code": "ABCD"}
        cog.fetch_invite = fake
        storage.data["verification"]["records"]["555"] = {"status": "fix", "steam_id": THEIRS, "answers": {}, "submitted_at": 0}
        i = Interaction(g, m)
        await cog.process_application(i, {"steam": "https://steamcommunity.com/id/your-helper-account/", "faceit": "na", "found": "x", "hopes": "y"})
        rec = storage.data["verification"]["records"]["555"]
        assert checked == [THEIRS] and rec["steam_id"] == THEIRS and rec["status"] == "approved"
    asyncio.run(run())


def test_everyone_turned_down_is_checked_again(monkeypatch):
    checked = []
    patch(monkeypatch, checked)
    async def gather(steam_id, th):
        checked.append(steam_id)
        return ev_with(steam_id=steam_id, hours=20.0 if steam_id.endswith("3") else 500.0)
    monkeypatch.setattr(vs, "gather_evidence", gather)
    async def run():
        g, m, cog = setup()
        async def fake(member, r): return {"code": "ABCD"}
        cog.fetch_invite = fake
        from test_flow import Member
        recs = storage.data["verification"]["records"]
        def add(uid, steam, by="automatic"):
            mem = Member(uid, g); g.members[uid] = mem
            recs[str(uid)] = {"status": "denied", "decided_by": by, "steam_id": steam, "answers": {},
                              "submitted_at": 1, "reapply_after": 9e12, "reasons": ["old"]}
            return mem
        wrong = add(1, OURS)            # pasted our account
        passes = add(2, "76561198000077772")   # passes now
        still = add(3, "76561198000077773")    # still under the hours
        hand = add(4, "76561198000077774", by="999")  # denied by staff: left alone
        recs["5"] = {"status": "denied", "decided_by": "automatic", "steam_id": "76561198000077775", "answers": {}}  # left the server
        out = await cog.recheck_denied(g)
        await asyncio.sleep(0.05)
        assert out["wrong_account"] == ["1"] and out["approve"] == ["2"]
        assert out["still_denied"] == 1 and out["left"] == 1 and out["checked"] == 3
        assert recs["1"]["status"] == "fix" and "steam_id" not in recs["1"]
        assert "our mistake" in wrong.dms[-1] and cog.why_cannot_apply(wrong) is None
        assert recs["2"]["status"] == "approved" and g.roles[1] in passes.roles and passes.dms
        assert recs["3"]["status"] == "denied" and recs["3"]["reapply_after"] == 9e12 and not still.dms
        assert recs["4"]["status"] == "denied" and not hand.dms and "76561198000077774" not in checked
        text = cog.recheck_summary(out)
        assert "<@1>" in text and "<@2>" in text and "1 are still turned down" in text
    asyncio.run(run())
