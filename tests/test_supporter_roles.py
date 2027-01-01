"""Donator/Supporter role sync and thank-you posting (cogs/supporter_roles.py),
driven with stand-in Discord objects and a stand-in database API, so no real
Discord or website is needed.

Run from the bot folder:  python -m pytest tests/test_supporter_roles.py
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DB_API_URL", "http://db-api.test")
os.environ.setdefault("SUPPORTER_API_TOKEN", "t" * 40)

import discord  # noqa: E402
import storage  # noqa: E402
from cogs import supporter_roles as S  # noqa: E402

D, SUP = "donator", "supporter"


# ---- plan_changes: the rules, no Discord at all ----------------------------

def test_gives_the_role_to_a_linked_member():
    adds, removes, granted, unlinked = S.plan_changes(
        [{"steamId": "1", "role": SUP}], {"1": "100"}, {}, {"100": set()})
    assert adds == [("100", SUP)] and removes == [] and granted == {"100": SUP} and unlinked == 0


def test_counts_holders_who_have_not_linked():
    adds, removes, granted, unlinked = S.plan_changes([{"steamId": "9", "role": D}], {}, {}, {})
    assert adds == [] and unlinked == 1


def test_upgrade_swaps_donator_for_supporter():
    adds, removes, granted, _ = S.plan_changes(
        [{"steamId": "1", "role": SUP}], {"1": "100"}, {"100": D}, {"100": {D}})
    assert adds == [("100", SUP)] and removes == [("100", D)] and granted == {"100": SUP}


def test_removes_a_role_the_bot_gave_when_it_ends():
    adds, removes, granted, _ = S.plan_changes([], {"1": "100"}, {"100": SUP}, {"100": {SUP}})
    assert removes == [("100", SUP)] and granted == {}


def test_never_removes_a_role_staff_gave_by_hand():
    adds, removes, granted, _ = S.plan_changes([], {"1": "100"}, {}, {"100": {SUP}})
    assert removes == [] and granted == {}


def test_member_not_in_the_server_is_waited_for():
    adds, removes, granted, _ = S.plan_changes([{"steamId": "1", "role": D}], {"1": "100"}, {}, {})
    assert adds == [] and granted == {}, "nothing given yet, so nothing recorded"


def test_removals_can_be_held_back():
    adds, removes, granted, _ = S.plan_changes([], {}, {"100": SUP}, {"100": {SUP}}, allow_removals=False)
    assert removes == [] and granted == {"100": SUP}


def test_only_proven_links_count():
    assert S.is_proven_link({"steam_id": "1", "steam_link_verified": True})
    assert not S.is_proven_link({"steam_id": "1", "steam_link_verified": False, "discord_username": "x"})
    assert not S.is_proven_link({"steam_id": "1"}), "/cs link typed ids never get roles"
    assert S.is_proven_link({"steam_id": "1", "discord_username": "x"}), "older launcher links still count"
    assert not S.is_proven_link({"steam_id": None, "steam_link_verified": True})


# ---- the cog, with stand-ins -----------------------------------------------

class Role:
    def __init__(self, i, name):
        self.id = i
        self.name = name
        self.mention = f"<@&{i}>"


class Member:
    def __init__(self, i, guild):
        self.id = i
        self.guild = guild
        self.roles = []
        self.dms = []

    async def add_roles(self, role, reason=None):
        self.roles.append(role)

    async def remove_roles(self, role, reason=None):
        self.roles.remove(role)

    async def send(self, text=None, **kw):
        self.dms.append(text)


class Guild:
    def __init__(self):
        self.id = 1
        self.roles = [Role(11, "Supporter"), Role(12, "Supporter+")]
        self.members = {}

    def get_role(self, i):
        return next((r for r in self.roles if r.id == i), None)

    def get_member(self, i):
        return self.members.get(i)


class Channel:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send(self, content=None, embed=None, **kw):
        if self.fail:
            raise discord.HTTPException(types.SimpleNamespace(status=500, reason="x"), "boom")
        self.sent.append(embed.description if embed else content)


class Bot:
    def __init__(self, guild, channel):
        self.guilds = [guild]
        self._channel = channel

    def get_channel(self, i):
        return self._channel


class FakeApi:
    def __init__(self):
        self.holders = []
        self.pending = []
        self.marked = []
        self.fail = False

    async def __call__(self, method, *args):
        if self.fail:
            raise S.ApiError("down")
        if method == "listRoleHolders":
            return self.holders
        if method == "listPendingThanks":
            return [p for p in self.pending if p["reference"] not in self.marked]
        if method == "markThanksPosted":
            self.marked.append(args[0])
            return True
        if method == "getRoleSummary":
            return {"role": None}
        raise AssertionError(method)


def make(channel=None):
    storage.data["players"] = {}
    storage.data["supporter_roles"] = {}
    S._settings()
    guild = Guild()
    bot = Bot(guild, channel or Channel())
    cog = S.SupporterRoles(bot)
    api = FakeApi()
    cog.call = api
    return cog, guild, api


def link(guild, uid, steam, proven=True):
    guild.members[uid] = Member(uid, guild)
    storage.data["players"][str(uid)] = {"steam_id": steam, "steam_link_verified": proven}
    return guild.members[uid]


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_sync_gives_swaps_and_removes_roles():
    cog, guild, api = make()
    buyer = link(guild, 100, "76561198000000002")
    faker = link(guild, 200, "76561198000000002", proven=False)
    api.holders = [{"steamId": "76561198000000002", "role": "donator", "lifetime": True}]
    report = run(cog.sync_roles())
    assert [r.name for r in buyer.roles] == ["Supporter"]
    assert faker.roles == [], "a typed-in link must not get a role"
    assert buyer.dms, "first grant sends a thank-you DM"

    api.holders = [{"steamId": "76561198000000002", "role": "supporter", "lifetime": True}]
    run(cog.sync_roles())
    assert [r.name for r in buyer.roles] == ["Supporter+"], "upgrade swaps the role"

    # Chargeback: the website stops listing them.
    api.holders = [{"steamId": "76561198000000009", "role": "donator"}]
    run(cog.sync_roles())
    assert buyer.roles == []
    assert storage.data["supporter_roles"]["granted"] == {}


def test_sync_changes_nothing_when_the_api_is_down():
    cog, guild, api = make()
    buyer = link(guild, 100, "76561198000000002")
    api.holders = [{"steamId": "76561198000000002", "role": "supporter"}]
    run(cog.sync_roles())
    api.fail = True
    report = run(cog.sync_roles())
    assert report["error"] and [r.name for r in buyer.roles] == ["Supporter+"]


def test_sync_holds_back_mass_removal_until_forced():
    cog, guild, api = make()
    members = [link(guild, 100 + i, f"7656119800000000{i}") for i in range(4)]
    api.holders = [{"steamId": f"7656119800000000{i}", "role": "donator"} for i in range(4)]
    run(cog.sync_roles())
    api.holders = []
    report = run(cog.sync_roles())
    assert report["held_back"] and all(m.roles for m in members)
    run(cog.sync_roles(force=True))
    assert not any(m.roles for m in members)


def test_thanks_are_posted_once_and_repeat_monthly_charges_are_skipped():
    channel = Channel()
    cog, guild, api = make(channel)
    api.pending = [
        {"reference": "CS-DON-AAAA", "post": True, "message": "the owner just picked up the Supporter role for life."},
        {"reference": "CS-SUB-BBBB", "post": False, "message": None},
    ]
    handled = run(cog.post_thanks())
    assert handled == 2
    assert channel.sent == ["the owner just picked up the Supporter role for life."]
    assert api.marked == ["CS-DON-AAAA", "CS-SUB-BBBB"]
    assert run(cog.post_thanks()) == 0 and len(channel.sent) == 1, "nothing is posted twice"


def test_thanks_wait_when_discord_refuses_the_post():
    channel = Channel(fail=True)
    cog, guild, api = make(channel)
    api.pending = [{"reference": "CS-DON-AAAA", "post": True, "message": "hi"}]
    assert run(cog.post_thanks()) == 0
    assert api.marked == [], "left waiting so it goes out next time"


def test_a_returning_member_gets_their_role_on_join():
    cog, guild, api = make()
    member = link(guild, 100, "76561198000000002")
    api.holders = [{"steamId": "76561198000000002", "role": "supporter"}]
    run(cog.sync_roles())
    member.roles = []  # left and came back
    run(cog.on_member_join(member))
    assert [r.name for r in member.roles] == ["Supporter+"]


# ---- memberships won in a cup, the Major or a giveaway (24 Dec 2026) -------

import time  # noqa: E402
from cogs import gift_messages as G  # noqa: E402

WINNER = "76561198000000002"


def gift(**extra):
    return {"ref": "cup2v2-7", "steamId": WINNER, "role": "supporter", "state": "running", "start": "2027-01-06",
            "until": "2027-01-13", "daysLeft": 7, "createdAt": int(time.time()) - 60, **extra}


def with_gifts(api):
    first = api.__call__

    async def call(method, *args):
        if method == "listGifts":
            if api.fail:
                raise S.ApiError("not_allowed")
            return api.gifts
        return await first(method, *args)
    api.gifts = []
    return call


def test_a_winner_is_told_once_and_not_thanked_for_paying():
    cog, guild, api = make()
    winner = link(guild, 100, WINNER)
    cog.call = with_gifts(api)
    api.holders = [{"steamId": WINNER, "role": "supporter", "lifetime": False, "gift": True}]
    api.gifts = [gift()]
    run(cog.sync_roles())
    assert [r.name for r in winner.roles] == ["Supporter+"]
    assert winner.dms == [], "no thank-you for a payment that never was"
    assert run(cog.tell_winners()) == 1
    assert winner.dms == ["You won **Supporter+** in the 2v2 cup. It runs until the end of 13 January 2027 and then "
                          "ends by itself."]
    assert run(cog.tell_winners()) == 0 and len(winner.dms) == 1
    # Paying later still gets the thank-you.
    winner.roles.clear()
    api.holders = [{"steamId": WINNER, "role": "supporter", "lifetime": False}]
    run(cog.sync_roles())
    assert winner.dms[-1].startswith("Thank you for supporting")


def test_a_winner_who_links_later_is_told_then():
    cog, guild, api = make()
    cog.call = with_gifts(api)
    api.gifts = [gift()]
    assert run(cog.tell_winners()) == 0
    winner = link(guild, 100, WINNER)
    assert run(cog.tell_winners()) == 1 and winner.dms


def test_a_failed_message_is_tried_again_but_closed_messages_are_not():
    cog, guild, api = make()
    winner = link(guild, 100, WINNER)
    cog.call = with_gifts(api)
    api.gifts = [gift()]
    tries = []

    async def broken(text=None, **kw):
        tries.append(text)
        raise error
    winner.send = broken
    error = discord.HTTPException(types.SimpleNamespace(status=500, reason="x"), "boom")
    run(cog.tell_winners())
    error = discord.Forbidden(types.SimpleNamespace(status=403, reason="x"), "closed")
    run(cog.tell_winners())
    run(cog.tell_winners())
    assert len(tries) == 2


def test_an_older_website_without_gifts_is_left_alone_for_an_hour():
    cog, guild, api = make()
    link(guild, 100, WINNER)
    cog.call = with_gifts(api)
    api.fail = True
    assert run(cog.tell_winners()) == 0
    api.fail = False
    api.gifts = [gift()]
    assert run(cog.tell_winners()) == 0
    cog._gifts_again_at = 0
    assert run(cog.tell_winners()) == 1


def test_a_gift_that_waits_says_when_it_starts():
    now = int(time.time())
    running = gift(ref="cup5v5-6", createdAt=now - 90000)
    waiting = gift(role="donator", state="waiting", start="2027-01-14", until="2027-01-20")
    told = {G.gift_key(running): "won"}
    (_, _, text, remember), = G.plan_messages([running, waiting], told, now)
    assert text == ("You won **Supporter** in the 2v2 cup. It starts on 14 January 2027, when your Supporter+ ends, "
                    "and runs until the end of 20 January 2027.")
    assert remember == "won"


def test_a_higher_gift_explains_where_the_lower_days_went():
    now = int(time.time())
    lower = gift(ref="cup5v5-6", role="donator", state="waiting", start="2027-01-14", until="2027-01-19",
                 createdAt=now - 90000)
    (_, _, text, _), = G.plan_messages([lower, gift()], {G.gift_key(lower): "won"}, now)
    assert text.endswith("The days you had left of Supporter are not lost: they go on from 14 January 2027.")


def test_a_saved_major_month_is_told_twice_and_again_after_paying_again():
    now = int(time.time())
    major = gift(ref="major-3", state="saved", start="", until="", daysLeft=30)
    told = {}

    def say(g):
        out = G.plan_messages([g], told, now + 90 * 86400 if told else now)
        for key, _, _, remember in out:
            told[key] = remember
        return [text for _, _, text, _ in out]
    assert say(major) == ["You won a free month of **Supporter+** in the Major. Your free month is saved. It starts "
                          "when the membership you pay for ends. Nothing changes in what Patreon charges you."]
    assert say(major) == []
    started = {**major, "state": "running", "start": "2027-08-10", "until": "2027-09-08"}
    assert say(started) == ["Your free month of **Supporter+** from the Major has started. It runs until the end of "
                            "8 September 2027 and then ends by itself."]
    assert say(started) == []
    assert say(major) == [None]
    assert len(say(started)) == 1


def test_old_gifts_get_no_message_out_of_the_blue_and_nothing_mentions_doubling():
    now = int(time.time())
    assert G.plan_messages([gift(createdAt=now - 4 * 86400)], {}, now) == []
    assert "our giveaway" in G.won_text(gift(ref="christmas-2026"), [])
    for state in ("running", "waiting", "saved"):
        text = G.won_text(gift(state=state), []).lower()
        assert "doubl" not in text and "drop" not in text
