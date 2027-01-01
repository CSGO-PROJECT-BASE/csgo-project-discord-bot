"""Supporter and Supporter+ as a giveaway prize (cogs/giveaway_membership.py,
25 Dec 2026). A stand-in Discord server and a stand-in database service that
keeps the real one's promises: one gift per giveaway and Steam ID."""
import asyncio
import json
import os
import sys
import time
import types
from datetime import datetime, timedelta, timezone

import discord
import pytest
from aiohttp import web

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import storage  # noqa: E402
from cogs import feedback_website, giveaway_membership as GM, giveaways as G, supporter_roles as SR  # noqa: E402
from test_creators_tickets_automod import guild, run  # noqa: E402,F401
from test_unmute_unlock_giveaways import interaction, admin  # noqa: E402

MID = "123456789012345678"
UNTIL = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()


TODAY = datetime.now(timezone.utc).date().isoformat()


def steam(n): return f"7656119800000{n:04d}"


class Service:
    def __init__(self):
        self.gifts, self.asked, self.paid = {}, [], {}
        self.down = self.old = False
        self.lose_answer = 0
        self.error = None
        self.start = TODAY

    async def ask(self, method, *args):
        self.asked.append((method, *args))
        if self.old:
            return None, "not_allowed", {"error": "not_allowed"}
        if self.down:
            return None, "it could not be reached", {}
        if method == "giftsReady":
            return {"ready": True, "maxDays": 31}, "", {}
        gift = args[0]
        assert method == "grantGift" and gift["ref"] == f"giveaway-{MID}" and isinstance(gift["days"], int)
        if self.error:
            return None, self.error, {"error": self.error}
        key = (gift["ref"], gift["steamId"])
        already = key in self.gifts
        if not already:
            pays = self.paid.get(gift["steamId"])
            if pays and (pays[0] == "supporter" or gift["role"] == "donator"):
                return None, "already_paid", {"error": "already_paid", "paid": pays[0], "life": pays[1]}
            self.gifts[key] = gift
        if self.lose_answer:
            self.lose_answer -= 1
            return None, "it could not be reached", {}
        return {"steamId": gift["steamId"], "role": gift["role"], "already": already,
                "state": "waiting" if self.start > TODAY else "running", "start": self.start, "until": UNTIL}, "", {}


@pytest.fixture
def service(monkeypatch):
    s = Service()
    monkeypatch.setattr(GM, "_ask", s.ask)

    async def saved(d):
        s.on_disk = json.loads(json.dumps(d["giveaways"]))
    s.on_disk = None
    monkeypatch.setattr(GM, "save_now", saved)
    monkeypatch.setattr(GM, "save_data", lambda d: None)
    monkeypatch.setattr(G, "save_data", lambda d: None)
    storage.data["giveaways"].clear()
    storage.data["players"].clear()
    GM._ending.clear()
    yield s
    storage.data["giveaways"].clear()


@pytest.fixture
def place(guild, service, monkeypatch):
    channel = guild.mk("giveaways")
    channel.edits = []

    async def fetch_message(mid):
        async def edit(**kw): channel.edits.append(kw)
        return types.SimpleNamespace(edit=edit)
    channel.fetch_message = fetch_message
    cog = G.Giveaways(types.SimpleNamespace(get_guild=lambda i: guild, guilds=[guild], add_view=lambda v: None))
    cog.staff = []

    async def tell(g, text): cog.staff.append(text)
    monkeypatch.setattr(cog, "_tell_staff", tell)
    return types.SimpleNamespace(guild=guild, channel=channel, cog=cog, service=service)


def link(member, n):
    storage.data["players"][str(member.id)] = {"steam_id": steam(n), "steam_link_verified": True}
    return member


def giveaway(place, entrants, role="supporter", days=30, **over):
    record = {"prize": "", "channel_id": place.channel.id, "guild_id": place.guild.id, "host_id": 1, "winners": 1,
              "end_time": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
              "entrants": [m.id for m in entrants], "ended": False, "balance_cents": 0, "stars": 0, "repeat": False,
              "duration_seconds": 3600, "membership": {"role": role, "days": days}}
    record.update(over)
    storage.data["giveaways"][MID] = record
    return record


def tick(place): run(G.Giveaways.check_giveaways.coro(place.cog))
def end(place, **kw): return run(place.cog._end_giveaway(MID, place.guild, **kw))
def said(place): return "\n".join(m.content or "" for m in place.channel.sent)


def test_the_winner_gets_it_with_nobody_doing_anything(place):
    w = link(place.guild.member("winner"), 1)
    g = giveaway(place, [w])
    tick(place)
    assert place.service.asked == [("grantGift", {"ref": f"giveaway-{MID}", "steamId": steam(1), "role": "supporter",
                                                  "days": 30, "holdIfPaid": True})]
    assert g["ended"] and g["members"][str(w.id)]["state"] == "given"
    assert "You won **Supporter+ for 30 days**" in said(place) and GM.nice_day(UNTIL) in said(place)
    assert len(w.dms) == 1 and w.dms[0].startswith("You won **Supporter+**") and "Thank you" not in w.dms[0]
    assert place.cog.staff == []
    for _ in range(3): tick(place)
    assert len(place.service.asked) == 1 and len(place.channel.sent) == 1 and len(w.dms) == 1


def test_the_lower_membership_is_the_services_donator(place):
    giveaway(place, [link(place.guild.member(), 1)], role="donator", days=1)
    tick(place)
    assert place.service.asked[0][1]["role"] == "donator"
    assert "**Supporter for 1 day**" in said(place)


def test_winners_are_on_disk_before_the_first_ask(place):
    w = link(place.guild.member(), 1)
    giveaway(place, [w])
    tick(place)
    disk = place.service.on_disk[MID]
    assert disk["ended"] and disk["members"][str(w.id)]["state"] == "waiting"
    assert disk["members"][str(w.id)]["steam"] == steam(1)


def test_nothing_is_given_when_the_disk_refuses(place, monkeypatch):
    async def broken(d): raise OSError("disk full")
    monkeypatch.setattr(GM, "save_now", broken)
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    tick(place)
    assert place.service.asked == [] and g["members"][str(w.id)]["state"] == "waiting"


@pytest.mark.parametrize("service_gave_it", [False, True])
def test_restart_in_the_middle(place, service_gave_it):
    """The bot died right after the winners were saved: same winner, one gift, announced once."""
    a, b = link(place.guild.member("a"), 1), link(place.guild.member("b"), 2)
    g = giveaway(place, [a, b], ended=True)
    GM.note_winners(g, [a.id])
    storage.data["giveaways"][MID] = json.loads(json.dumps(g))     # as read back from data.json
    if service_gave_it:
        place.service.gifts[(f"giveaway-{MID}", steam(1))] = {"ref": 1}
    tick(place); tick(place)
    assert list(place.service.gifts) == [(f"giveaway-{MID}", steam(1))]
    assert said(place).count("Congratulations") == 1 and f"<@{a.id}>" in said(place)
    assert place.channel.edits and place.channel.edits[0]["view"] is None
    assert len(a.dms) == 1 and b.dms == []


def test_service_down_when_it_ends(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.down = True
    tick(place)
    r = g["members"][str(w.id)]
    assert r["state"] == "waiting" and "keep trying" in said(place) and w.dms == [] and place.cog.staff == []
    for _ in range(12): tick(place)
    assert r["tries"] == GM.QUICK_TRIES                    # then slower
    assert len(place.cog.staff) == 1 and "keep trying" in place.cog.staff[0] and steam(1) in place.cog.staff[0]
    place.service.down = False
    r["next"] = 0
    tick(place); tick(place)
    assert r["state"] == "given" and len(place.channel.sent) == 2 and len(w.dms) == 1


def test_lost_answer_never_gives_twice(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.lose_answer = 2
    for _ in range(4): tick(place)
    assert len(place.service.gifts) == 1 and len(place.service.asked) == 3
    assert g["members"][str(w.id)]["state"] == "given" and len(w.dms) == 1


def test_old_service_keeps_the_win(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.old = True
    tick(place)
    assert g["members"][str(w.id)]["state"] == "waiting" and "VPS" in g["members"][str(w.id)]["problem"]


def test_gives_up_after_two_weeks_and_tells_staff(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.down = True
    tick(place)
    g["members"][str(w.id)].update(since=time.time() - GM.GIVE_UP_SECONDS - 5, next=0)
    tick(place); tick(place)
    assert g["members"][str(w.id)]["state"] == "gave_up"
    assert len(place.cog.staff) == 1 and "may have been given" in place.cog.staff[0]


def test_winner_who_already_pays_keeps_the_days_for_later(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.paid[steam(1)] = ("supporter", False)
    tick(place)
    r = g["members"][str(w.id)]
    assert r["state"] == "held" and not place.service.gifts
    assert "pay" not in said(place) and "saved" in w.dms[0] and "Their days are saved" in place.cog.staff[0]
    tick(place)
    assert len(place.service.asked) == 1                   # once an hour, not every 30 seconds
    g["end_time"] = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    tick(place)
    assert MID in storage.data["giveaways"]                # not forgotten after 60 days
    place.service.paid.clear()
    r["next"] = 0
    tick(place)
    assert r["state"] == "given" and len(w.dms) == 2 and len(place.channel.sent) == 1


def test_paying_supporter_who_wins_the_better_one_gets_it_at_once(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.paid[steam(1)] = ("donator", False)
    tick(place)
    assert g["members"][str(w.id)]["state"] == "given"


def test_member_for_life_goes_to_staff(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.paid[steam(1)] = ("supporter", True)
    tick(place)
    assert g["members"][str(w.id)]["state"] == "refused" and "another prize" in place.cog.staff[0]


def test_second_gift_follows_the_first(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.start = (datetime.now(timezone.utc) + timedelta(days=12)).date().isoformat()
    tick(place); tick(place)
    assert g["members"][str(w.id)]["state"] == "given" and len(place.service.asked) == 1
    assert GM.nice_day(place.service.start) in w.dms[0] and "in a minute" not in said(place)


def test_charged_back_winner_is_not_exposed_and_staff_hear(place):
    w = link(place.guild.member(), 1)
    giveaway(place, [w])
    place.service.error = "chargeback"
    tick(place); tick(place)
    assert "charged" not in said(place) and "Staff have been told" in said(place)
    assert len(place.cog.staff) == 1 and "charged back" in place.cog.staff[0] and len(place.service.asked) == 1


def test_only_linked_members_are_drawn_and_can_enter(place):
    was_linked, w = place.guild.member("unlinked"), link(place.guild.member("ok"), 2)
    typed = place.guild.member("typed")
    storage.data["players"][str(typed.id)] = {"steam_id": steam(3)}      # typed in, not proven
    giveaway(place, [was_linked, typed, w], winners=3)
    assert end(place) == [w.id]
    g = giveaway(place, [], end_time=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    it = interaction(place.guild, typed, types.SimpleNamespace(id=int(MID)))
    run(G.GiveawayView().enter.callback(it))
    assert "Connect Discord" in it.said[-1] and g["entrants"] == []


def test_nobody_linked_nobody_wins(place):
    giveaway(place, [place.guild.member()])
    assert end(place) == [] and "nobody won" in said(place) and place.service.asked == []


def test_two_discords_with_one_steam_account_win_once(place):
    a, b = link(place.guild.member("a"), 1), link(place.guild.member("b"), 1)
    giveaway(place, [a, b], winners=2)
    assert len(end(place)) == 1 and len(place.service.gifts) == 1


def test_steam_account_is_fixed_at_the_draw(place):
    w = link(place.guild.member(), 1)
    giveaway(place, [w])
    place.service.down = True
    tick(place)
    link(w, 9)
    place.service.down = False
    tick(place)
    assert list(place.service.gifts) == [(f"giveaway-{MID}", steam(1))]


def test_reroll_takes_nothing_back_and_staff_read_who_has_what(place):
    a, b = link(place.guild.member("a"), 1), link(place.guild.member("b"), 2)
    g = giveaway(place, [a])
    end(place)
    g["entrants"].append(b.id)
    it = interaction(place.guild, admin(place.guild))
    run(G.Giveaways.reroll.callback(place.cog, it, MID))
    assert "takes nothing" in it.said[-1]
    assert len(place.service.gifts) == 2 and g["members"][str(a.id)]["state"] == "given"
    note = place.cog.staff[-1]
    assert f"Before: <@{a.id}> keeps it until" in note and f"New: <@{b.id}> has it until" in note
    run(G.Giveaways.reroll.callback(place.cog, interaction(place.guild, admin(place.guild)), MID))
    assert "nobody" in place.cog.staff[-1] and len(place.service.gifts) == 2


def test_no_reroll_while_a_gift_is_still_being_tried(place):
    a, b = link(place.guild.member("a"), 1), link(place.guild.member("b"), 2)
    g = giveaway(place, [a])
    place.service.down = True
    end(place)
    g["entrants"].append(b.id)
    it = interaction(place.guild, admin(place.guild))
    run(G.Giveaways.reroll.callback(place.cog, it, MID))
    assert it.said[-1].startswith("Not rerolled") and list(g["members"]) == [str(a.id)]
    assert end(place, reroll=True) is None


def test_ended_twice_at_the_same_moment(place):
    a, b = link(place.guild.member("a"), 1), link(place.guild.member("b"), 2)
    giveaway(place, [a, b])

    async def both():
        real = place.service.ask

        async def slow(*args):
            await asyncio.sleep(0.02)
            return await real(*args)
        GM._ask = slow
        try:
            await asyncio.gather(place.cog._end_giveaway(MID, place.guild), place.cog._end_giveaway(MID, place.guild),
                                 G.Giveaways.check_giveaways.coro(place.cog))
        finally:
            GM._ask = real
    run(both())
    assert len(place.service.gifts) == 1 and len(place.service.asked) == 1 and len(place.channel.sent) == 1


def test_the_check_does_not_congratulate_while_the_message_is_on_its_way(place):
    w = link(place.guild.member(), 1)
    giveaway(place, [w])
    real = place.channel.send

    async def slow(*args, **kw):
        await G.Giveaways.check_giveaways.coro(place.cog)
        return await real(*args, **kw)
    place.channel.send = slow
    end(place)
    place.channel.send = real
    tick(place)
    assert len(place.channel.sent) == 1 and len(w.dms) == 1 and not GM.busy(MID)


def test_ten_winners_fit_in_one_message(place):
    people = [link(place.guild.member(f"p{n}"), n) for n in range(1, 11)]
    giveaway(place, people, winners=10)
    place.service.paid[steam(3)] = ("supporter", False)
    assert len(end(place)) == 10 and len(place.service.gifts) == 9
    (message,) = place.channel.sent
    assert len(message.content) < 1500 and message.content.count("it's on your launcher account") == 1


def test_connection_lost_right_after_the_message(place):
    w = link(place.guild.member(), 1)
    giveaway(place, [w])
    real = place.channel.fetch_message

    async def lost(mid): raise OSError("connection lost")
    place.channel.fetch_message = lost
    tick(place)
    place.channel.fetch_message = real
    GM._ending.clear()                                     # a restart, or the ten minutes are over
    tick(place); tick(place)
    assert len(place.channel.sent) == 1 and len(place.service.asked) == 1 and len(w.dms) == 1


def test_message_refused_by_discord_is_sent_later(place):
    w = link(place.guild.member(), 1)
    giveaway(place, [w])
    real = place.channel.send

    async def refused(*a, **kw):
        raise discord.HTTPException(types.SimpleNamespace(status=503, reason="down"), "down")
    place.channel.send = refused
    end(place)
    place.channel.send = real
    tick(place); tick(place)
    assert said(place).count("Congratulations") == 1 and len(place.service.gifts) == 1


def test_stop_in_the_middle_of_a_reroll_staff_still_hear(place):
    a, b = link(place.guild.member("a"), 1), link(place.guild.member("b"), 2)
    g = giveaway(place, [a, b])
    end(place)
    first = next(iter(g["members"]))
    other = b.id if first == str(a.id) else a.id
    GM.note_winners(g, [other], [first])                   # and here the bot stopped
    storage.data["giveaways"][MID] = json.loads(json.dumps(g))
    tick(place); tick(place)
    notes = [t for t in place.cog.staff if t.startswith("Reroll")]
    assert len(notes) == 1 and f"Before: <@{first}> keeps it" in notes[0] and f"New: <@{other}> has it" in notes[0]


def test_held_win_given_late_is_still_known(place):
    w = link(place.guild.member(), 1)
    g = giveaway(place, [w])
    place.service.paid[steam(1)] = ("supporter", False)
    tick(place)
    g["end_time"] = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    place.service.paid.clear()
    g["members"][str(w.id)]["next"] = 0
    tick(place); tick(place)
    assert GM.won_by_gift(w.id) and MID in storage.data["giveaways"]
    g["members"][str(w.id)]["until"] = "2026-01-01"
    tick(place)
    assert MID not in storage.data["giveaways"]


def test_no_thank_you_for_a_membership_that_was_won(place):
    w, payer = link(place.guild.member(), 1), link(place.guild.member(), 2)
    g = giveaway(place, [w])
    end(place)
    assert GM.won_by_gift(w.id) and GM.won_by_gift(str(w.id)) and not GM.won_by_gift(payer.id)
    g["members"][str(w.id)]["until"] = "2026-01-01"
    assert not GM.won_by_gift(w.id)                         # over: buying it later is thanked for


def start(place, monkeypatch, **kw):
    from cogs import set_roles
    monkeypatch.setattr(set_roles, "ping_for", lambda g, k: None)
    monkeypatch.setattr(set_roles, "allowed", lambda g, k: discord.AllowedMentions.none())
    it = interaction(place.guild, admin(place.guild), channel=place.channel)
    run(G.Giveaways.start.callback(place.cog, it, "1d", **kw))
    return it


def test_start_command(place, monkeypatch):
    it = start(place, monkeypatch, membership="Supporter+")
    (g,) = storage.data["giveaways"].values()
    assert g["membership"] == {"role": "supporter", "days": 30} and G.prize_line(g) == "Supporter+ for 30 days"
    assert "**Supporter+ for 30 days**" in it.said[-1] and "Only members who connected" in it.said[-1]
    embed = place.channel.sent[-1].embed
    assert "Supporter+ for 30 days" in embed.title and "Connect Discord" in embed.description


def test_start_command_refusals(place, monkeypatch):
    for kw, word in ((dict(days=5), "Pick the"), (dict(membership="Supporter", repeat=True), "can't repeat"),
                     (dict(membership="Supporter", winners=11), "at most 10"),
                     (dict(membership="Supporter", stars=5), "not both")):
        assert word in start(place, monkeypatch, **kw).said[-1]
    place.service.old = True
    assert "No giveaway started" in start(place, monkeypatch, membership="Supporter").said[-1]
    assert storage.data["giveaways"] == {} and place.channel.sent == []


def test_a_giveaway_without_membership_never_asks(place):
    w = place.guild.member()
    g = giveaway(place, [w], prize="AWP")
    del g["membership"]
    tick(place); tick(place)
    assert place.service.asked == [] and "members" not in g and "**AWP**" in said(place)


def test_the_real_ask_over_http(monkeypatch):
    seen = []
    replies = [(200, {"result": {"ready": True}}), (400, {"error": "not_allowed"}), (500, None),
               (409, {"error": "already_paid", "life": True})]

    async def handler(request):
        seen.append((request.headers["Authorization"], await request.json()))
        status, body = replies[len(seen) - 1]
        return web.json_response(body, status=status) if body is not None else web.Response(status=status, text="<html>")

    async def go():
        app = web.Application(); app.router.add_post("/bot/rpc", handler)
        runner = web.AppRunner(app); await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0); await site.start()
        monkeypatch.setattr(feedback_website, "API_URL", f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")
        monkeypatch.setattr(feedback_website, "API_TOKEN", "test")
        out = [await GM.why_not_ready(), await GM.why_not_ready(), await GM._ask("grantGift", {"a": 1}),
               await GM._ask("grantGift", {"a": 1})]
        await runner.cleanup()
        out.append(await GM._ask("giftsReady"))
        await feedback_website.close_http()
        return out
    ready, old, broken, paid, gone = asyncio.run(go())
    assert ready == "" and old == GM.NOT_READY and broken[1] == "it answered 500"
    assert paid[1] == "already_paid" and paid[2]["life"] is True and gone[1] == "it could not be reached"
    assert seen[2] == ("Bearer test", {"method": "grantGift", "args": [{"a": 1}]})
