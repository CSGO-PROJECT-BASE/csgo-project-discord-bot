"""Drives the cog's decision paths with stand-in Discord objects, to catch
mistakes in the approve / deny / review / fix plumbing."""
import asyncio, os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord
from cogs import verification as V
from cogs import verify_sources as vs
import storage


class Msg:
    _n = 1000
    def __init__(self, content="", embed=None):
        Msg._n += 1; self.id = Msg._n; self.content = content; self.embeds = [embed] if embed else []; self.edited = None
    async def edit(self, **kw): self.edited = kw
    async def delete(self): pass

class Chan:
    def __init__(self): self.sent = []
    async def send(self, content=None, embed=None, view=None, **kw):
        m = Msg(content or "", embed); self.sent.append((m, view)); return m
    async def fetch_message(self, mid):
        for m, _ in self.sent:
            if m.id == mid: return m
        raise discord.NotFound(types.SimpleNamespace(status=404, reason="x"), "gone")

class Role:
    def __init__(self, i): self.id = i

class Member:
    def __init__(self, i, guild):
        self.id = i; self.guild = guild; self.roles = []; self.dms = []; self.mention = f"<@{i}>"
        self.display_avatar = types.SimpleNamespace(url="http://a"); self.display_name = f"m{i}"
    def __str__(self): return f"member{self.id}"
    async def send(self, embed=None, **kw): self.dms.append(embed.description)
    async def add_roles(self, r, reason=None): self.roles.append(r)
    async def remove_roles(self, r, reason=None): self.roles.remove(r)

class Guild:
    def __init__(self):
        self.roles = {1: Role(1), 2: Role(2)}; self.chans = {10: Chan(), 11: Chan()}; self.members = {}
    def get_member(self, i): return self.members.get(i)
    def get_role(self, i): return self.roles.get(i)
    def get_channel(self, i): return self.chans.get(i)


def setup():
    storage.data["verification"]["records"].clear()
    c = storage.data["verification"]["config"]
    c.update(verified_role_id=1, awaiting_role_id=2, review_channel_id=11, panel_channel_id=10)
    g = Guild(); m = Member(555, g); g.members[555] = m
    cog = V.Verification(bot=None)
    return g, m, cog


def ev_with(**kw):
    ev = vs.Evidence(steam_id="76561198000000009", steam_name="Tester", profile_public=True, game_details_public=True,
                     hours=500.0, vac_bans=0, game_bans=0, trust=90.0, trust_source="t", vaclive_flags=0)
    ev.offer_premier(9000, "x"); ev.sources = {"csst.at": "ok"}
    for k, v in kw.items(): setattr(ev, k, v)
    return ev


def test_review_then_staff_approve():
    async def run():
        g, m, cog = setup()
        rec = storage.data["verification"]["records"].setdefault("555", {"steam_id": "76561198000000009", "answers": {"faceit": "N/A", "found": "tiktok", "hopes": "5v5"}, "submitted_at": 1})
        ev = ev_with(trust=60.0)
        text = await cog.apply_outcome(g, m, rec, ev, vs.decide(ev, vs.Thresholds()))
        assert "admin" in text and rec["status"] == "review"
        assert g.roles[2] in m.roles
        msg, view = g.chans[11].sent[0]
        assert "waiting for a manual review" in msg.content and isinstance(view, V.ReviewView)
        assert storage.data["verification"]["review_messages"][str(msg.id)] == "555"
        admin = Member(1, g)
        out = await cog.approve(g, "555", admin)
        assert out.startswith("Approved") and rec["status"] == "approved"
        assert g.roles[1] in m.roles and g.roles[2] not in m.roles
        assert m.dms and "same Steam account" in m.dms[-1]
        assert msg.edited and msg.edited["view"] is None
        assert storage.data["players"]["555"]["steam_id"] == "76561198000000009"
    asyncio.run(run())


def test_auto_deny_sets_cooldown_and_blocks_button():
    async def run():
        g, m, cog = setup()
        rec = storage.data["verification"]["records"].setdefault("555", {"steam_id": "x", "answers": {}, "submitted_at": 1})
        ev = ev_with(hours=20.0)
        text = await cog.apply_outcome(g, m, rec, ev, vs.decide(ev, vs.Thresholds()))
        assert "wasn't accepted" in text and "20 hours" in text
        assert "apply again" in cog.why_cannot_apply(m)
    asyncio.run(run())


def test_auto_approve_and_fix():
    async def run():
        g, m, cog = setup()
        rec = storage.data["verification"]["records"].setdefault("555", {"steam_id": "76561198000000009", "answers": {}, "submitted_at": 1})
        ev = ev_with()
        text = await cog.apply_outcome(g, m, rec, ev, vs.decide(ev, vs.Thresholds()))
        assert "verified" in text and g.roles[1] in m.roles
        assert cog.why_cannot_apply(m) == "You're already verified."
        m.roles.clear(); rec["status"] = None
        ev = ev_with(profile_public=False, hours=None)
        text = await cog.apply_outcome(g, m, rec, ev, vs.decide(ev, vs.Thresholds()))
        assert "Nearly there" in text and rec["status"] == "fix"
    asyncio.run(run())


# ---- 7 Oct 2026: deny, recheck, reset and double approve ----------------------

def _approved():
    g, m, cog = setup()
    rec = storage.data["verification"]["records"].setdefault(
        "555", {"steam_id": "76561198000000009", "answers": {}, "submitted_at": 1})
    rec["status"] = "approved"; m.roles.append(g.roles[1])
    return g, m, cog, rec


def test_denying_a_verified_member_takes_verified_away():
    async def run():
        g, m, cog, rec = _approved()
        out = await cog.deny(g, "555", ["cheating"], Member(1, g))
        assert rec["status"] == "denied" and g.roles[1] not in m.roles
        assert "Verified role has been taken away" in out
        # someone who never had it: the reply is as before
        g2, m2, cog2 = setup()
        assert await cog2.deny(g2, "555", ["no"], Member(1, g2)) == "Denied <@555>."
    asyncio.run(run())


def test_recheck_that_now_fails_takes_verified_away(monkeypatch):
    async def run():
        g, m, cog, rec = _approved()
        low = ev_with(hours=20.0)
        async def checks(uid, steam_id, answers): return low, vs.decide(low, vs.Thresholds())
        async def not_ours(*a, **k): return False
        monkeypatch.setattr(cog, "run_checks", checks); monkeypatch.setattr(V, "is_our_own_account", not_ours)
        out = await cog.recheck(g, "555")
        assert "Denied" in out and "taken away" in out and g.roles[1] not in m.roles
        # a recheck that still passes changes nothing
        g, m, cog, rec = _approved()
        fine = ev_with()
        async def checks2(uid, steam_id, answers): return fine, vs.decide(fine, vs.Thresholds())
        monkeypatch.setattr(cog, "run_checks", checks2)
        out = await cog.recheck(g, "555")
        assert out == "Rechecked. Result: Approved." and g.roles[1] in m.roles
    asyncio.run(run())


def test_second_approve_does_nothing_and_two_at_once_run_once():
    async def run():
        g, m, cog, rec = _approved()
        admin = Member(1, g)
        out = await cog.approve(g, "555", admin)
        assert "already approved" in out and not m.dms
        # two reviewers at the same moment: only one approval runs
        g, m, cog = setup()
        storage.data["verification"]["records"]["555"] = {"steam_id": "76561198000000009", "answers": {}, "status": "review"}
        first, second = await asyncio.gather(cog.approve(g, "555", admin), cog.approve(g, "555", Member(2, g)))
        assert sorted([first.startswith("Approved"), second.startswith("Approved")]) == [False, True]
        assert len(m.dms) == 1 and m.roles.count(g.roles[1]) == 1
    asyncio.run(run())


def test_a_typed_link_is_not_a_duplicate_but_a_proven_one_is():
    storage.data["verification"]["records"].clear()
    storage.data["players"].clear()
    storage.data["players"]["9"] = {"steam_id": "765", "steam_link_verified": False}
    assert V.find_other_user_with_steam("765", "555") is None
    storage.data["players"]["9"]["steam_link_verified"] = True
    assert V.find_other_user_with_steam("765", "555") == "9"
    storage.data["players"].clear()
    storage.data["verification"]["records"]["8"] = {"steam_id": "765", "status": "approved"}
    assert V.find_other_user_with_steam("765", "555") == "8"
    storage.data["verification"]["records"].clear()


def test_old_reports_are_trimmed_but_what_staff_use_is_kept():
    recs = storage.data["verification"]["records"]; recs.clear()
    now = 10_000_000.0
    recs["1"] = {"status": "approved", "decided_at": now - 40 * 86400, "steam_id": "s", "answers": {"a": 1},
                 "reasons": ["r"], "evidence": {"big": 1}, "passed": ["p"], "invite": "sent"}
    recs["2"] = {"status": "approved", "decided_at": now - 5 * 86400, "evidence": {"big": 1}, "passed": ["p"]}
    recs["3"] = {"status": "review", "decided_at": None, "evidence": {"big": 1}}
    assert V.Verification.trim_old_records(now) == 1
    assert recs["1"] == {"status": "approved", "decided_at": now - 40 * 86400, "steam_id": "s", "answers": {"a": 1},
                         "reasons": ["r"], "invite": "sent"}
    assert "evidence" in recs["2"] and "evidence" in recs["3"]
    assert V.Verification.trim_old_records(now) == 0
    recs.clear()


def test_clean_faceit():
    assert V.clean_faceit("N/A") is None
    assert V.clean_faceit("https://www.faceit.com/en/players/AceaS/stats") == "AceaS"
    assert V.clean_faceit("  s1mple ") == "s1mple"
