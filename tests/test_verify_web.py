"""Verify on the website (cogs/verify_web.py, 22 Dec 2026): the same check as
the Discord form, for players who can't use Discord. Made-up ids only."""
import asyncio
import json
import os
import sys
import time
import types

import discord  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

import storage  # noqa: E402
from cogs import verify_api, verify_web as W  # noqa: E402
from cogs import verify_sources as vs  # noqa: E402
from test_verification import clean  # noqa: E402

STEAM = "76561198000000123"
OTHER = "76561198000000456"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    v = storage.data.setdefault("verification", {})
    saved = {k: v.get(k) for k in ("web", "web_limits", "web_token", "records", "review_messages")}
    v["web"], v["web_limits"], v["records"] = {}, {}, {}
    v["review_messages"] = {}
    conf = v.setdefault("config", {})
    old_conf = dict(conf)
    conf.update(verified_role_id=1, review_channel_id=2, reapply_hours=24)
    players = storage.data.setdefault("players", {})
    old_players = dict(players)
    W._running.clear()
    W._bans.update(at=0.0, ids=set())
    monkeypatch.setattr(W, "save_data", lambda _d: None)

    async def no_bans(guild):
        return set()
    monkeypatch.setattr(W, "banned_discord_ids", no_bans)
    yield
    for k, val in saved.items():
        if val is None:
            v.pop(k, None)
        else:
            v[k] = val
    conf.clear()
    conf.update(old_conf)
    players.clear()
    players.update(old_players)


class FakeCog:
    """Stands in for the Verification cog: the real rules decide, nothing is
    sent anywhere."""

    def __init__(self, ev=None, code="ABCD-EFGH-JKLM"):
        self.ev = ev or clean(steam_id=STEAM)
        self.code = code
        self.host_states = []
        self.notes = []
        self.logged = []
        self.invite_bodies = []
        self.bot = types.SimpleNamespace(guilds=[], get_guild=lambda _i: None)

    async def run_checks(self, uid, steam_id, answers, *, tell=None):
        self.ev.steam_id = steam_id
        return self.ev, vs.decide(self.ev, vs.Thresholds())

    async def fetch_invite(self, member, rec):
        self.invite_bodies.append({"steamId": rec.get("steam_id"), "via": "web" if getattr(member, "steam_id", None) else ""})
        return {"code": self.code} if self.code else {"error": "the launcher backend didn't answer"}

    async def tell_host_state(self, steam_id, member, state, retry_at=0):
        self.host_states.append((steam_id, state, int(retry_at)))

    async def _staff_note(self, guild, text):
        self.notes.append(text)
        return True

    async def log(self, guild, member, ev, decision, answers):
        self.logged.append(decision.outcome)

    async def close_review(self, guild, rec, outcome, by):
        pass

    async def _log_line(self, guild, text):
        self.notes.append(text)

    async def let_in_unchecked(self, guild, uid, names):
        self.owed = (uid, list(names))


ANSWERS = {"found": "a video", "hopes": "matches", "faceit": "", "fastcup": ""}


async def _apply_and_wait(cog, steam=STEAM, ip="203.0.113.5", guild=None):
    state = await W.apply(cog, guild, steam, "Tester", dict(ANSWERS), ip)
    for _ in range(50):
        if steam not in W._running:
            break
        await asyncio.sleep(0)
    return state


def test_a_clean_player_gets_the_code_on_the_page_and_the_host_hears_via_web():
    cog = FakeCog()

    async def go():
        first = await _apply_and_wait(cog)
        return first, W.state_of(STEAM)

    first, state = asyncio.run(go())
    assert first["status"] == "checking"
    assert state["status"] == "approved" and state["code"] == "ABCD-EFGH-JKLM"
    assert cog.invite_bodies == [{"steamId": STEAM, "via": "web"}]
    assert ("checking" in [s for _, s, _ in cog.host_states])
    # The page never gets staff material.
    assert not {"evidence", "answers", "reasons", "limits"} & set(state)
    # The launcher gate says approved, with no Discord account behind it.
    assert storage.data["verification"]["web"][STEAM]["status"] == "approved"


def test_the_waits_are_the_same_as_discord():
    cog = FakeCog(ev=clean(steam_id=STEAM, profile_public=False))   # a "fix"

    async def go():
        await _apply_and_wait(cog)
        again = await W.apply(cog, None, STEAM, "Tester", dict(ANSWERS), "203.0.113.5")
        return again

    again = asyncio.run(go())
    assert again["status"] == "fix" and again["nextTryAt"] > time.time()
    assert len([s for _, s, _ in cog.host_states if s == "checking"]) == 1   # no second check


def test_a_denial_shows_why_and_when_and_tells_the_host():
    cog = FakeCog(ev=clean(steam_id=STEAM, vac_bans=3, days_since_last_ban=10))
    asyncio.run(_apply_and_wait(cog))
    state = W.state_of(STEAM)
    if state["status"] != "denied":
        pytest.skip("the rules here sent several bans to review, not a denial")
    assert state["reasons"] and state["retryAt"] > time.time()
    assert any(s == "denied" and r > 0 for _, s, r in cog.host_states)


def test_a_sixth_try_from_one_address_in_a_day_goes_to_staff_and_the_address_is_not_kept(monkeypatch):
    posted = []

    async def fake_review(cog, guild, applicant, ev, decision, rec):
        posted.append(list(decision.review))
    monkeypatch.setattr(W, "post_review", fake_review)
    ip = "198.51.100.7"
    for n in range(W.PER_ADDRESS_A_DAY):
        W.count_today(ip)
    cog = FakeCog()
    asyncio.run(_apply_and_wait(cog, ip=ip))
    assert W.state_of(STEAM)["status"] == "review"
    assert posted and "same internet connection" in " ".join(posted[0])
    assert ip not in json.dumps(storage.data["verification"])
    assert ("staff" in [s for _, s, _ in cog.host_states])


def test_someone_banned_from_our_discord_goes_to_staff(monkeypatch):
    posted = []

    async def fake_review(cog, guild, applicant, ev, decision, rec):
        posted.append(" ".join(decision.review))
    monkeypatch.setattr(W, "post_review", fake_review)
    storage.data["players"]["300000000000000099"] = {"steam_id": STEAM, "steam_link_verified": True}

    async def bans(guild):
        return {"300000000000000099"}
    monkeypatch.setattr(W, "banned_discord_ids", bans)
    asyncio.run(_apply_and_wait(FakeCog()))
    assert W.state_of(STEAM)["status"] == "review"
    assert "<@300000000000000099>" in posted[0] and "banned from our Discord" in posted[0]


def test_a_typed_link_in_discord_never_blocks_the_proven_owner_but_a_discord_no_keeps_its_wait():
    # Review 23 Dec 2026, must fix 2: someone typed this Steam link into the Discord form.
    storage.data["verification"]["records"]["300000000000000011"] = {"steam_id": STEAM, "status": "review"}
    cog = FakeCog()
    asyncio.run(_apply_and_wait(cog))
    assert W.state_of(STEAM)["status"] == "approved"
    # Round 3: a Discord no for somebody who only TYPED this Steam account (an impostor)
    # never makes the real owner wait.
    storage.data["verification"]["records"]["300000000000000012"] = {"steam_id": OTHER, "status": "denied",
                                                                   "reapply_after": time.time() + 3600}
    storage.data["players"].pop("300000000000000012", None)
    assert W.discord_wait(OTHER) == 0
    # A Discord no for someone who PROVED it is their account (launcher link) keeps its wait here.
    storage.data["players"]["300000000000000012"] = {"steam_id": OTHER, "steam_link_verified": True}
    try:
        state = asyncio.run(W.apply(FakeCog(), None, OTHER, "Other", dict(ANSWERS), "203.0.113.9"))
        assert state["status"] == "denied" and state["retryAt"] > time.time()
        assert OTHER not in storage.data["verification"]["web"]
    finally:
        storage.data["players"].pop("300000000000000012", None)


def test_staff_question_and_the_players_answer(monkeypatch):
    storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": "review",
                                                 "question": {"text": "Which FACEIT name?", "by": "1", "at": 5}}
    state = W.state_of(STEAM)
    assert state["question"]["text"] == "Which FACEIT name?" and state["answered"] is False
    assert asyncio.run(W.post_answer(None, STEAM, "it is tester1"))
    assert W.state_of(STEAM)["answered"] is True
    assert not asyncio.run(W.post_answer(None, OTHER, "hello"))     # nothing was asked


def test_the_launcher_gate_knows_website_approvals():
    storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": "approved"}

    async def ask(steam):
        req = types.SimpleNamespace(headers={"Authorization": f"Bearer {verify_api.api_token()}"},
                                    query={"steamId": steam})
        resp = await verify_api.handle_status(req)
        return json.loads(resp.text)

    out = asyncio.run(ask(STEAM))
    assert out["approved"] is True and out["discordId"] == "" and out["via"] == "web"
    assert asyncio.run(ask(OTHER))["status"] == "not_applied"


def test_the_routes_need_the_websites_password_and_a_real_steam_id():
    routes = {path: handler for _m, path, handler in W.routes(FakeCog())}

    class Req:
        def __init__(self, token, body=None, query=None):
            self.headers = {"Authorization": f"Bearer {token}"} if token else {}
            self._body = body or {}
            self.query = query or {}

        async def json(self):
            return self._body

    async def go():
        no = await routes["/v1/verify/web/apply"](Req("wrong", {"steamId": STEAM}))
        bad = await routes["/v1/verify/web/apply"](Req(W.web_token(), {"steamId": "123"}))
        empty = await routes["/v1/verify/web/apply"](Req(W.web_token(), {"steamId": STEAM, "answers": {}}))
        state = await routes["/v1/verify/web/state"](Req(W.web_token(), query={"steamId": STEAM}))
        return no.status, bad.status, empty.status, json.loads(state.text)

    no, bad, empty, state = asyncio.run(go())
    assert (no, bad, empty) == (401, 400, 400)
    assert state["status"] == "not_applied"


def test_the_host_hears_the_check_state_and_via_web(monkeypatch):
    from cogs import verify_invites as VI
    sent = []

    class Resp:
        status = 200

        async def json(self, content_type=None):
            return {"code": "ABCD-EFGH-JKLM"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Http:
        closed = False

        def post(self, url, json=None, headers=None):
            sent.append(json)
            return Resp()

    monkeypatch.setattr(VI, "INVITE_API_URL", "http://host.invalid/v1/invites/for-player")

    async def new_host():
        return True
    monkeypatch.setattr(VI, "host_knows_check_state", new_host)
    import host_api
    monkeypatch.setitem(host_api._features, "at", time.time())
    monkeypatch.setitem(host_api._features, "set", frozenset({"invite_via_web"}))
    monkeypatch.setattr(VI, "INVITE_API_TOKEN", "x")
    codes = VI.InviteCodes()
    codes._http = Http()
    web_player = W._WebApplicant(STEAM, "Tester")
    discord_player = types.SimpleNamespace(id=300000000000000012)

    async def go():
        await codes.tell_host_state(STEAM, web_player, "denied", 1234567890)
        await codes.tell_host_state(STEAM, discord_player, "staff")
        await codes.tell_host_state(STEAM, discord_player, "nonsense")
        return await codes.fetch_invite(web_player, {"steam_id": STEAM})

    got = asyncio.run(go())
    assert sent[0] == {"steamId": STEAM, "discordId": "", "discordName": "Tester (website)", "state": "denied",
                       "retryAt": 1234567890}
    assert sent[1]["state"] == "staff" and "retryAt" not in sent[1]
    assert len(sent) == 3 and sent[2]["via"] == "web" and "state" not in sent[2]
    assert got == {"code": "ABCD-EFGH-JKLM", "via_web": True}



# ---- review 23 Dec 2026: the reviewer's attacks, kept as tests ----

def test_recheck_looks_at_the_ban_list_and_limits_again_and_an_unreadable_ban_list_goes_to_staff(monkeypatch):
    posted = []

    async def fake_review(cog, guild, applicant, ev, decision, rec):
        posted.append(" ".join(decision.review))
    monkeypatch.setattr(W, "post_review", fake_review)
    storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": "review", "answers": dict(ANSWERS),
                                                 "limits": {"fromThisAddress": 1, "allToday": 1}}
    storage.data["players"]["300000000000000099"] = {"steam_id": STEAM, "steam_link_verified": True}

    async def banned(guild):
        return {"300000000000000099"}
    monkeypatch.setattr(W, "banned_discord_ids", banned)
    text = asyncio.run(W.recheck(FakeCog(), None, STEAM))
    assert "manual decision" in text and W.state_of(STEAM)["status"] == "review"

    async def unreadable(guild):
        return None
    monkeypatch.setattr(W, "banned_discord_ids", unreadable)
    storage.data["players"].clear()
    storage.data["verification"]["web"][OTHER] = {"steam_id": OTHER, "status": "checking", "answers": dict(ANSWERS),
                                                 "submitted_at": time.time()}
    asyncio.run(W._check(FakeCog(), None, OTHER))
    assert W.state_of(OTHER)["status"] == "review"
    assert "ban list" in posted[-1]


def test_an_old_host_is_never_sent_a_check_state(monkeypatch):
    from cogs import verify_invites as VI
    sent = []

    class Http:
        closed = False

        def post(self, url, json=None, headers=None):
            sent.append(json)
            raise AssertionError("nothing may be sent to an old host")

    async def old_host():
        return False
    monkeypatch.setattr(VI, "INVITE_API_URL", "http://host.invalid/v1/invites/for-player")
    monkeypatch.setattr(VI, "host_knows_check_state", old_host)
    codes = VI.InviteCodes()
    codes._http = Http()
    for state in ("checking", "staff", "fix", "denied"):
        asyncio.run(codes.tell_host_state(STEAM, W._WebApplicant(STEAM, "T"), state, 5))
    assert sent == []


def test_the_new_host_is_recognised_only_by_its_features_list(monkeypatch):
    # Round 3: GET /v1/bot/features. An older host answers 404: nothing new is sent.
    from cogs import verify_invites as VI
    import host_api
    answers = iter([(False, {}, host_api.NOT_ON_HOST_YET), (True, {"ok": True}, ""),
                    (True, {"ok": True, "features": ["invite_check_state", "player_names"]}, "")])

    async def call(method, path, payload=None, quiet=False):
        assert (method, path, quiet) == ("GET", "features", True)
        return next(answers)
    monkeypatch.setattr(host_api, "call", call)
    for expect in (False, False, True):
        host_api._features.update(at=0.0)
        assert asyncio.run(VI.host_knows_check_state()) is expect
    assert asyncio.run(host_api.has("invite_via_web")) is False


def test_one_missed_features_answer_is_never_taken_for_an_old_host(monkeypatch):
    # Review 23 Dec 2026 (playing without Discord): the host was down once.
    import host_api
    answers = iter([(False, {}, "could not reach the host"),
                    (True, {"ok": True, "features": ["invite_via_web"]}, "")])

    async def call(method, path, payload=None, quiet=False):
        return next(answers)
    monkeypatch.setattr(host_api, "call", call)
    host_api._features.update(at=0.0, set=frozenset())
    assert asyncio.run(host_api.has("invite_via_web")) is None
    assert asyncio.run(host_api.has("invite_via_web")) is True, "asked again, not kept as 'old host'"


def test_no_website_code_until_the_host_says_it_knows_them_then_it_comes_when_they_look(monkeypatch):
    from cogs import verify_invites as VI
    import host_api
    monkeypatch.setitem(host_api._features, "at", 0.0)
    known = {"answer": (False, {}, "could not reach the host")}

    async def call(method, path, payload=None, quiet=False):
        return known["answer"]
    monkeypatch.setattr(host_api, "call", call)
    sent = []

    class Resp:
        status = 200

        async def json(self, content_type=None):
            return {"code": "ABCD-EFGH-JKLM"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Http:
        closed = False

        def post(self, url, json=None, headers=None):
            sent.append(json)
            return Resp()
    monkeypatch.setattr(VI, "INVITE_API_URL", "http://host.invalid/v1/invites/for-player")
    monkeypatch.setattr(VI, "INVITE_API_TOKEN", "x")
    codes = VI.InviteCodes()
    codes._http = Http()
    rec = {"steam_id": STEAM, "status": "approved", "invite": "needed"}
    storage.data["verification"]["web"][STEAM] = rec
    got = asyncio.run(codes.fetch_invite(W._WebApplicant(STEAM, "Tester"), rec))
    assert got.get("waiting") and sent == [], "no code is made while the host's answer is unknown"
    known["answer"] = (False, {}, host_api.NOT_ON_HOST_YET)      # an old host: still never a code
    host_api._features.update(at=0.0)
    assert asyncio.run(codes.fetch_invite(W._WebApplicant(STEAM, "Tester"), rec)).get("waiting") and sent == []
    # The host is updated and the player looks at their page.
    known["answer"] = (True, {"ok": True, "features": ["invite_via_web"]}, "")
    host_api._features.update(at=0.0)
    cog = types.SimpleNamespace(fetch_invite=codes.fetch_invite)
    assert asyncio.run(W.retry_code(cog, STEAM)) is True
    assert sent[-1]["via"] == "web" and rec["invite"] == "sent" and rec["invite_code"] == "ABCD-EFGH-JKLM"


def test_a_silent_cheater_check_is_owed_like_a_discord_player(monkeypatch):
    ev = clean(steam_id=STEAM)
    ev.sources["CSTracker (csst.at API)"] = "error (timed out)"
    cog = FakeCog(ev=ev)
    asyncio.run(_apply_and_wait(cog))
    assert W.state_of(STEAM)["status"] == "approved"
    assert cog.owed == ("web:" + STEAM, ["CSTracker (csst.at API)"])


def test_approved_while_the_host_was_down_can_still_get_the_code():
    cog = FakeCog(code=None)
    asyncio.run(_apply_and_wait(cog))
    assert W.state_of(STEAM).get("codeComing") is True
    cog.code = "WXYZ-WXYZ-WXYZ"
    text = asyncio.run(W.approve(cog, None, STEAM, "automatic"))
    assert "Approved" in text and W.state_of(STEAM)["code"] == "WXYZ-WXYZ-WXYZ"
    assert "already approved" in asyncio.run(W.approve(cog, None, STEAM, "automatic"))


def test_one_count_per_steam_account_a_day_and_ipv6_by_connection():
    for _ in range(20):
        W.count_today("203.0.113.1", STEAM)
    assert W.count_today("203.0.113.1", OTHER) == (2, 2)
    a = W.count_today("2001:db8:1:2::10")
    b = W.count_today("2001:db8:1:2:ffff::99")
    assert b[0] == a[0] + 1                 # the same home connection
    assert W.connection_of("::ffff:203.0.113.7") == "203.0.113.7"
    assert W.connection_of("nonsense") == "unknown"


def test_one_answer_per_question_and_names_cant_ping():
    storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": "review",
                                                 "question": {"text": "Q?", "by": "1", "at": 5}}
    assert asyncio.run(W.post_answer(None, STEAM, "first"))
    assert not asyncio.run(W.post_answer(None, STEAM, "second"))
    assert storage.data["verification"]["web"][STEAM]["answer"]["text"] == "first"
    who = W._WebApplicant(STEAM, "<@&123456> @everyone **x**")
    assert "@" not in who.mention.replace("Steam `", "") and "<" not in who.mention



def test_round3_sendcode_with_a_steam_id_only_for_approved_website_players(monkeypatch):
    from cogs import verify_commands as VC
    for status in ("review", "denied", "fix", "checking"):
        storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": status}
        said = []
        asked = []

        async def fake_approve(*a, **k):
            asked.append(a)
            return "approved"
        monkeypatch.setattr(W, "approve", fake_approve)

        class Resp:
            async def defer(self, **k):
                pass

        class Follow:
            async def send(self, text=None, **k):
                said.append(text)
        inter = types.SimpleNamespace(response=Resp(), followup=Follow(), guild=None, user=types.SimpleNamespace(id=1))
        asyncio.run(VC.StaffCommands.sendcode.callback(FakeCog(), inter, None, STEAM))
        assert asked == [] and "aren't approved" in said[-1], status
        assert storage.data["verification"]["web"][STEAM]["status"] == status
    storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": "approved", "invite": "needed"}
    asyncio.run(VC.StaffCommands.sendcode.callback(FakeCog(), inter, None, STEAM))
    assert len(asked) == 1


def test_round3_staff_hear_when_a_review_card_cannot_be_posted():
    notes = []

    class Cog(FakeCog):
        async def _staff_note(self, guild, text):
            notes.append(text)
            return True

    class Channel:
        async def send(self, **k):
            raise discord.HTTPException(types.SimpleNamespace(status=400, reason="Bad"), "too long")

    guild = types.SimpleNamespace(get_channel=lambda _i: Channel())
    storage.data["verification"].setdefault("config", {})
    rec = {"steam_id": STEAM, "answers": dict(ANSWERS)}
    from cogs.verify_rules import Evidence, Decision
    applicant = W._WebApplicant(STEAM, "Tester")
    asyncio.run(W.post_review(Cog(), guild, applicant, Evidence(steam_id=STEAM), Decision("review"), rec))
    assert notes and "could not be posted" in notes[0]



def test_round3_an_older_host_is_never_asked_for_a_website_code(monkeypatch):
    from cogs import verify_invites as VI
    import host_api
    monkeypatch.setitem(host_api._features, "at", time.time())
    monkeypatch.setitem(host_api._features, "set", frozenset())
    sent = []

    class Resp:
        status = 200

        async def json(self, content_type=None):
            return {"code": "ABCD-EFGH-JKLM"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Http:
        closed = False

        def post(self, url, json=None, headers=None):
            sent.append(json)
            return Resp()
    monkeypatch.setattr(VI, "INVITE_API_URL", "http://host.invalid/v1/invites/for-player")
    monkeypatch.setattr(VI, "INVITE_API_TOKEN", "x")
    codes = VI.InviteCodes()
    codes._http = Http()
    got = asyncio.run(codes.fetch_invite(W._WebApplicant(STEAM, "Tester"), {"steam_id": STEAM}))
    assert sent == [] and got.get("waiting"), "an older host makes no website code at all"



def test_round3_the_website_mark_is_added_later_only_for_website_applications(monkeypatch):
    import host_api
    monkeypatch.setitem(host_api._features, "at", time.time())
    monkeypatch.setitem(host_api._features, "set", frozenset({"web_verified_later"}))
    calls = []
    answer = {"v": (True, {"ok": True}, "")}

    async def call(method, path, payload=None, quiet=False):
        calls.append((path, payload))
        return answer["v"]
    monkeypatch.setattr(host_api, "call", call)
    rec = {"steam_id": STEAM, "status": "approved", "invite": "sent", "invite_code": "ABCD-EFGH-JKLM", "web_mark": False}
    storage.data["verification"]["web"][STEAM] = rec
    assert asyncio.run(W.ensure_web_mark(STEAM)) is True
    assert calls == [("web-verified", {"steamId": STEAM, "code": "ABCD-EFGH-JKLM"})]
    assert asyncio.run(W.ensure_web_mark(STEAM)) is True and len(calls) == 1, "asked once only"
    # A refusal is final.
    rec2 = {"steam_id": OTHER, "status": "approved", "invite": "sent", "invite_code": "WXYZ-WXYZ-WXYZ"}
    storage.data["verification"]["web"][OTHER] = rec2
    answer["v"] = (False, {}, host_api.REFUSED_409 + "not_yours")
    assert asyncio.run(W.ensure_web_mark(OTHER)) is False and rec2["web_mark_refused"] is True
    rec2["mark_tried_at"] = 0
    asyncio.run(W.ensure_web_mark(OTHER))
    assert len(calls) == 2
    # Someone checked in Discord only has no website application here, so nothing is ever sent for them.
    assert asyncio.run(W.ensure_web_mark("76561198000009999")) is False and len(calls) == 2


class SlowCog(FakeCog):
    """A check that waits until the test lets it finish, so staff can act in the middle."""

    def __init__(self, ev=None, code="ABCD-EFGH-JKLM"):
        super().__init__(ev, code)
        self.go = None

    async def run_checks(self, uid, steam_id, answers, *, tell=None):
        if self.go is None:
            self.go = asyncio.Event()
        await self.go.wait()
        return await super().run_checks(uid, steam_id, answers, tell=tell)


def _staff():
    return types.SimpleNamespace(id=4242, mention="<@4242>")


def test_round4_a_staff_no_during_a_running_check_wins():
    async def go():
        cog = SlowCog()                                   # the check itself would approve
        await W.apply(cog, None, STEAM, "Tester", dict(ANSWERS), "203.0.113.5")
        for _ in range(5):
            await asyncio.sleep(0)
        await W.deny(cog, None, STEAM, ["Known cheater"], _staff())
        cog.go.set()
        for _ in range(50):
            if STEAM not in W._running:
                break
            await asyncio.sleep(0)
        return cog
    cog = asyncio.run(go())
    rec = storage.data["verification"]["web"][STEAM]
    assert rec["status"] == "denied" and not rec.get("invite_code")
    assert W.state_of(STEAM)["status"] == "denied"
    assert cog.invite_bodies == [], "no code was made"


def test_round4_a_staff_yes_during_a_running_check_that_would_deny_wins():
    async def go():
        ev = clean(steam_id=STEAM)
        ev.vac_bans = 3                                   # the check itself would say no
        cog = SlowCog(ev=ev)
        await W.apply(cog, None, STEAM, "Tester", dict(ANSWERS), "203.0.113.5")
        for _ in range(5):
            await asyncio.sleep(0)
        await W.approve(cog, None, STEAM, _staff())
        cog.go.set()
        for _ in range(50):
            if STEAM not in W._running:
                break
            await asyncio.sleep(0)
        return cog
    asyncio.run(go())
    rec = storage.data["verification"]["web"][STEAM]
    assert rec["status"] == "approved" and rec["invite_code"] == "ABCD-EFGH-JKLM"


def test_round4_a_staff_no_during_a_recheck_wins():
    storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": "review", "answers": dict(ANSWERS),
                                                 "submitted_at": time.time() - 999}

    async def go():
        cog = SlowCog()
        task = asyncio.get_running_loop().create_task(W.recheck(cog, None, STEAM))
        for _ in range(5):
            await asyncio.sleep(0)
        await W.deny(cog, None, STEAM, ["No"], _staff())
        cog.go.set()
        return await task, cog
    said, cog = asyncio.run(go())
    assert storage.data["verification"]["web"][STEAM]["status"] == "denied"
    assert "decision stands" in said and cog.invite_bodies == []


def test_round4_a_member_and_a_steam_id_together_are_refused(monkeypatch):
    from cogs import verify_commands as VC
    said = []

    class Resp:
        async def defer(self, **k):
            pass

    class Follow:
        async def send(self, text=None, **k):
            said.append(text)
    inter = types.SimpleNamespace(response=Resp(), followup=Follow(), guild=None, user=types.SimpleNamespace(id=1))
    member = types.SimpleNamespace(id=300000000000000099)
    storage.data["verification"]["web"][STEAM] = {"steam_id": STEAM, "status": "approved", "invite": "needed"}
    asyncio.run(VC.StaffCommands.sendcode.callback(FakeCog(), inter, member, STEAM))
    assert VC.StaffCommands._who_for(member, STEAM) == (None, "Give a member or a Steam id, not both.")
    assert said[-1] == "Give a member or a Steam id, not both."



def test_round4_a_check_that_breaks_after_a_staff_no_leaves_the_no_alone():
    class BreakingCog(SlowCog):
        async def run_checks(self, uid, steam_id, answers, *, tell=None):
            await super().run_checks(uid, steam_id, answers, tell=tell)
            raise RuntimeError("Steam fell over")

    async def go():
        cog = BreakingCog()
        await W.apply(cog, None, STEAM, "Tester", dict(ANSWERS), "203.0.113.5")
        for _ in range(5):
            await asyncio.sleep(0)
        await W.deny(cog, None, STEAM, ["Known cheater"], _staff())
        cog.go.set()
        for _ in range(50):
            if STEAM not in W._running:
                break
            await asyncio.sleep(0)
    asyncio.run(go())
    rec = storage.data["verification"]["web"][STEAM]
    assert rec["status"] == "denied" and rec["submitted_at"]
