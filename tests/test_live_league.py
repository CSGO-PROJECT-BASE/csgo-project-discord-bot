"""4 Oct 2026. Stand-in server tests for the set-roles channel, the live
numbers (counters, daily info, update ping, match ping, region roles, the
when-to-play picture) and league teams in Discord (roles, private channels,
asking for availability, the board, search pings, disbanded teams)."""
import asyncio, datetime, itertools, os, sys, time, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord
import pytest

import storage
import when_to_play_card as card
from cogs import host_feed, set_roles as SR, live_info as LI, live_regions, league as LG

_ids = itertools.count(9000)
UTC = datetime.timezone.utc


class Role:
    def __init__(self, guild, name, mentionable=False):
        self.id = next(_ids); self.name = name; self.guild = guild; self.mentionable = mentionable
        self.mention = f"<@&{self.id}>"; self.deleted = False
    def __hash__(self): return self.id
    def __eq__(self, o): return getattr(o, "id", None) == self.id
    def __lt__(self, o): return True
    @property
    def members(self): return [m for m in self.guild.members if self in m.roles]
    async def edit(self, name=None, reason=None): self.name = name
    async def delete(self, reason=None):
        self.deleted = True; self.guild.roles.remove(self)
        for m in self.guild.members:
            if self in m.roles: m.roles.remove(self)


class Msg:
    def __init__(self, chan, content, **kw):
        self.id = next(_ids); self.channel = chan; self.content = content; self.kw = kw
        self.pinned = False; self.deleted = False
    async def pin(self, reason=None): self.pinned = True


class Chan:
    def __init__(self, guild, name, kind="text", category=None, overwrites=None):
        self.guild, self.id, self.name, self.kind, self.category = guild, next(_ids), name, kind, category
        self.overwrites = dict(overwrites or {}); self.mention = f"<#{self.id}>"; self.messages = []
        self.renames = 0
    @property
    def channels(self): return [c for c in self.guild.channels if c.category is self]
    async def send(self, content=None, **kw):
        m = Msg(self, content, **kw); self.messages.append(m); return m
    async def edit(self, name=None, reason=None, **kw):
        if name is not None: self.name = name; self.renames += 1
    async def delete(self, reason=None): self.guild.channels.remove(self)
    def get_partial_message(self, mid):
        chan = self
        class P:
            async def delete(self_inner):
                for m in chan.messages:
                    if m.id == mid: m.deleted = True
            async def edit(self_inner, content=None, **kw):
                for m in chan.messages:
                    if m.id == mid and not m.deleted:
                        m.content = content; return m
                raise discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "gone")
        return P()


class Member:
    def __init__(self, guild, name):
        self.id = next(_ids); self.guild = guild; self.name = name; self.roles = []; self.bot = False
        self.mention = f"<@{self.id}>"; self.guild_permissions = discord.Permissions.none()
        guild.members.append(self)
    def __hash__(self): return self.id
    def __eq__(self, o): return getattr(o, "id", None) == self.id
    def __str__(self): return self.name
    async def add_roles(self, *roles, reason=None):
        for r in roles:
            if r not in self.roles: self.roles.append(r)
    async def remove_roles(self, *roles, reason=None):
        for r in roles:
            if r in self.roles: self.roles.remove(r)


class Guild:
    def __init__(self):
        self.id = next(_ids); self.name = "CS:GO Project"; self.members = []; self.channels = []
        self.default_role = Role(self, "@everyone"); self.verified = Role(self, "Verified")
        self.roles = [self.default_role, self.verified]
        self.me = Member(self, "bot"); self.me.top_role = Role(self, "Bot")
    @property
    def text_channels(self): return [c for c in self.channels if c.kind == "text"]
    def get_role(self, rid): return next((r for r in self.roles if r.id == rid), None)
    def get_channel(self, cid): return next((c for c in self.channels if c.id == cid), None)
    def get_member(self, uid): return next((m for m in self.members if m.id == uid), None)
    async def create_role(self, name, mentionable=False, reason=None):
        r = Role(self, name, mentionable); self.roles.append(r); return r
    async def create_category(self, name, overwrites=None, reason=None):
        c = Chan(self, name, "category", overwrites=overwrites); self.channels.append(c); return c
    async def create_text_channel(self, name, category=None, overwrites=None, topic=None, reason=None, position=None):
        c = Chan(self, name, "text", category, overwrites); self.channels.append(c); return c
    async def create_voice_channel(self, name, category=None, overwrites=None, reason=None):
        c = Chan(self, name, "voice", category, overwrites); self.channels.append(c); return c


class Bot:
    def __init__(self, guild): self.guilds = [guild]
    def add_view(self, view): pass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture
def world(monkeypatch):
    d = storage.data
    for key in ("set_roles", "live_info", "league"):
        d.pop(key, None)
    d["players"].clear()
    guild = Guild()
    d["verification"]["config"]["verified_role_id"] = guild.verified.id
    monkeypatch.setattr(storage, "save_data", lambda *_a, **_k: None)
    for mod in (SR, LI, LG):
        monkeypatch.setattr(mod, "save_data", lambda *_a, **_k: None)
    async def no_sleep(_s): return None
    monkeypatch.setattr(LI.asyncio, "sleep", no_sleep)
    return guild


def link(member, steam, proven=True):
    storage.data["players"][str(member.id)] = {"steam_id": steam, "steam_name": member.name, "cs_name": None,
                                              "steam_link_verified": proven}


def interaction_for(member):
    sent = []
    class Resp:
        def is_done(self): return False
        async def send_message(self, text, **kw): sent.append(text)
        async def defer(self, **kw): pass
    return types.SimpleNamespace(user=member, guild=member.guild, response=Resp(),
                                 followup=types.SimpleNamespace(send=None)), sent


# ---------------------------------------------------------------- set roles

def test_button_gives_then_takes_role(world):
    member = Member(world, "p"); member.roles.append(world.verified)
    inter, sent = interaction_for(member)
    run(SR.toggle(inter, "updates"))
    role = SR.role_for(world, "updates")
    assert role is not None and role.name == "Updates" and role in member.roles
    run(SR.toggle(inter, "updates"))
    assert role not in member.roles and len(sent) == 2


def test_unverified_member_gets_no_role(world):
    member = Member(world, "new")
    inter, sent = interaction_for(member)
    run(SR.toggle(inter, "pugs"))
    assert SR.role_for(world, "pugs") is None and "verified" in sent[0]


def test_only_looking_to_play_is_pingable_by_members(world):
    run(SR.make_channel(world))
    assert SR.role_for(world, "lfp").mentionable is True
    assert all(SR.role_for(world, k).mentionable is False for k in SR.ROLE_KEYS if k != "lfp")
    chan = world.get_channel(SR.conf()["channel_id"])
    assert chan.name == "set-roles" and chan.overwrites[world.default_role].view_channel is False
    assert len(chan.messages) == 1


def test_ping_is_empty_without_role(world):
    assert SR.ping_for(world, "updates") == ""
    assert SR.allowed(world, "updates").roles is False


def test_panel_view_fits_discord_limits(world):
    async def build(): return SR.SetRolesView()
    view = run(build())
    assert len(view.children) == len(SR.ROLE_DEFS) + 1
    ids = [c.custom_id for c in view.children]
    assert len(set(ids)) == len(ids) and max(c.row for c in view.children) <= 4


# ---------------------------------------------------------------- live info

def feed(**over):
    f = {"ok": True, "teamsKnown": True, "teams": [],
         "now": {"minuteAt": int(time.time()), "online": 14, "searching": 7, "inMatch": 5,
                 "serversBusy": 1, "serversTotal": 4, "teamsSearching": []},
         "yesterday": {"peakOnline": 31, "uniquePlayers": 88, "matches": 23, "newPlayers": 6,
                       "topUnboxes": [{"player": "@everyone *x*", "item": "AK-47 | Redline", "rarity": 5,
                                       "statTrak": True, "float": 0.01234}]},
         "hoursMondayFirstUk": [[(d + 1) * (h if 17 <= h <= 22 else 0.5) for h in range(24)] for d in range(7)],
         "countries": {}}
    f.update(over)
    return f


def use_feed(monkeypatch, value):
    async def get_feed(fresh=False): return value
    monkeypatch.setattr(host_feed, "get_feed", get_feed)
    monkeypatch.setattr(host_feed, "STATS_TOKEN", "t")


def test_counter_names():
    names = LI.counter_names({"online": 14, "searching": 7, "serversBusy": 1, "serversTotal": 4})
    assert names["online"].endswith("Players online: 14") and names["servers"].endswith("1 of 4")
    assert all(len(n) <= 100 for n in names.values())


def test_setup_makes_locked_counters_and_renames_only_on_change(world, monkeypatch):
    made = run(LI.make_everything(world))
    assert len(made) == 7 and run(LI.make_everything(world)) == []
    cog = LI.LiveInfo(Bot(world))
    online = world.get_channel(LI.conf()["counter_ids"]["online"])
    assert online.kind == "voice" and online.overwrites[world.default_role].connect is False
    assert run(cog.update_counters(world, feed())) == 3
    assert online.name.endswith("14")
    assert run(cog.update_counters(world, feed())) == 0 and online.renames == 1


def test_counters_rename_at_once_but_never_past_discords_limit(world, monkeypatch):
    run(LI.make_everything(world))
    cog = LI.LiveInfo(Bot(world))
    online = world.get_channel(LI.conf()["counter_ids"]["online"])
    clock = [1000.0]
    monkeypatch.setattr(LI.time, "monotonic", lambda: clock[0])
    def numbers(n):
        f = feed(); f["now"]["online"] = n; return f
    run(cog.update_counters(world, numbers(1)))
    clock[0] += 30
    run(cog.update_counters(world, numbers(5)))       # second rename in ten minutes: allowed
    assert online.name.endswith("Players online: 5") and online.renames == 2
    clock[0] += 30
    run(cog.update_counters(world, numbers(6)))       # third would break the limit: waits
    assert online.name.endswith("Players online: 5") and online.renames == 2
    clock[0] += LI.RENAME_WINDOW_SECONDS
    run(cog.update_counters(world, numbers(6)))       # ten minutes on: shows the new number
    assert online.name.endswith("Players online: 6") and online.renames == 3

def test_old_numbers_are_not_shown_as_now(world):
    run(LI.make_everything(world))
    cog = LI.LiveInfo(Bot(world))
    stale = feed(); stale["now"]["minuteAt"] = int(time.time()) - 3600
    assert run(cog.update_counters(world, stale)) == 0


def test_daily_text_cleans_names():
    text = LI.daily_text(feed()["yesterday"])
    assert "Matches played: **23**" in text and "New players: **6**" in text
    assert "StatTrak AK-47" in text and "0.0123" in text
    assert "@everyone" not in text and "*x*" not in text


def test_daily_text_shows_best_drops():
    # 4 Nov 2026: the best end of match drops, with their price, names cleaned.
    yesterday = dict(feed()["yesterday"], topDrops=[
        {"player": "@here Bob", "item": "AWP | Asiimov", "statTrak": False, "float": 0.2, "priceCents": 9000, "price": "\u00a372.00"},
        {"player": "Amy", "item": "M4A4 | Howl", "statTrak": True, "float": 0.1, "priceCents": 8000, "price": ""},
    ])
    text = LI.daily_text(yesterday)
    assert "Best drops of the day" in text and "Asiimov" in text and "\u00a372.00" in text
    assert "StatTrak M4A4" in text and "@here" not in text
    # No drops, no section (older host).
    assert "Best drops" not in LI.daily_text(feed()["yesterday"])


def test_daily_posts_once_a_day(world, monkeypatch):
    run(LI.make_everything(world)); use_feed(monkeypatch, feed())
    cog = LI.LiveInfo(Bot(world))
    monkeypatch.setattr(LI, "uk_now", lambda utc=None: datetime.datetime(2026, 10, 5, 9, 2, tzinfo=UTC))
    assert run(cog.check_daily(world)) is True and run(cog.check_daily(world)) is False
    monkeypatch.setattr(LI, "uk_now", lambda utc=None: datetime.datetime(2026, 10, 6, 8, 59, tzinfo=UTC))
    assert run(cog.check_daily(world)) is False
    assert len(world.get_channel(LI.conf()["daily_channel_id"]).messages) == 1


def test_update_ping_first_run_silent_then_pings(world, monkeypatch):
    updates = run(world.create_text_channel("updates"))
    run(SR.ensure_role(world, "updates"))
    cog = LI.LiveInfo(Bot(world))
    version = {"v": "1.5.1"}
    async def fetch(): return version["v"]
    monkeypatch.setattr(cog, "fetch_version", fetch)
    assert run(cog.check_update(world)) is None and updates.messages == []
    assert run(cog.check_update(world)) is None
    version["v"] = "1.5.2"
    assert run(cog.check_update(world)) == "1.5.2"
    assert len(updates.messages) == 1 and SR.role_for(world, "updates").mention in updates.messages[0].content
    assert "1.5.2" in updates.messages[0].content
    assert run(cog.check_update(world)) is None and len(updates.messages) == 1
    version["v"] = None  # update server unreachable: nothing happens, nothing forgotten
    assert run(cog.check_update(world)) is None and LI.conf()["last_version"] == "1.5.2"


def test_update_post_refused_is_tried_again(world, monkeypatch):
    updates = run(world.create_text_channel("updates"))
    cog = LI.LiveInfo(Bot(world))
    LI.conf()["last_version"] = "1.0"
    async def fetch(): return "1.1"
    monkeypatch.setattr(cog, "fetch_version", fetch)
    real = updates.send
    async def refuse(*a, **k): raise discord.HTTPException(types.SimpleNamespace(status=500, reason="x"), "x")
    updates.send = refuse
    with pytest.raises(discord.HTTPException):
        run(cog.check_update(world))
    assert LI.conf()["last_version"] == "1.0"
    updates.send = real
    assert run(cog.check_update(world)) == "1.1"


def test_read_version():
    assert LI.read_version({"version": " 1.5.1 "}) == "1.5.1"
    assert LI.read_version({"version": ""}) is None and LI.read_version([]) is None


def test_match_ping_threshold_and_gap(world, monkeypatch):
    run(LI.make_everything(world)); run(SR.ensure_role(world, "pugs"))
    cog = LI.LiveInfo(Bot(world))
    quiet = feed(); quiet["now"]["searching"] = 3
    use_feed(monkeypatch, quiet)
    assert run(cog.check_pugs(world)) is False
    use_feed(monkeypatch, feed())
    assert run(cog.check_pugs(world)) is True and run(cog.check_pugs(world)) is False
    alerts = world.get_channel(LI.conf()["alerts_channel_id"])
    assert len(alerts.messages) == 1 and "7 players" in alerts.messages[0].content


def test_continents():
    assert live_regions.continent_for("gb") == "Europe" and live_regions.continent_for("US") == "North America"
    assert live_regions.continent_for("BR") == "South America" and live_regions.continent_for("JP") == "Asia"
    assert live_regions.continent_for("AU") == "Oceania" and live_regions.continent_for("ZA") == "Africa"
    assert live_regions.continent_for("") is None and live_regions.continent_for("ZZ") is None
    codes = [c for group in live_regions._CONTINENT_CODES.values() for c in group.split()]
    assert len(codes) == len(set(codes))


def test_region_roles_proven_links_only_and_hide(world):
    a, b, c = Member(world, "a"), Member(world, "b"), Member(world, "c")
    link(a, "111"); link(b, "222", proven=False); link(c, "333")
    f = feed(countries={"111": "GB", "222": "US", "333": "BR"})
    assert run(LI.sync_regions(world, f)) == 2
    assert [r.name for r in a.roles] == ["Europe"] and b.roles == [] and [r.name for r in c.roles] == ["South America"]
    SR.conf()["region_hidden"].append(str(a.id))
    run(LI.sync_regions(world, f))
    assert a.roles == [] and str(a.id) not in LI.conf()["region_granted"]
    # moved country: old role off, new one on
    run(LI.sync_regions(world, feed(countries={"333": "JP"})))
    assert [r.name for r in c.roles] == ["Asia"]


def test_region_from_ping():
    # Windows says United States but the ping to Germany says Europe
    assert live_regions.region_for("US", 35) == "Europe" and live_regions.region_for("CA", 79) == "Europe"
    assert live_regions.region_for("BR", 50) == "Europe" and live_regions.region_for("AU", 20) == "Europe"
    assert live_regions.region_for("", 40) == "Europe" and live_regions.region_for("ZZ", 40) == "Europe"
    # a real North American ping keeps the Windows answer
    assert live_regions.region_for("US", 80) == "North America" and live_regions.region_for("US", 130) == "North America"
    # no ping, or a broken one: Windows answer
    assert live_regions.region_for("US") == "North America" and live_regions.region_for("US", -1) == "North America"
    assert live_regions.region_for("US", "35") == "North America" and live_regions.region_for("US", True) == "North America"
    # Asia and Africa near Europe are not overruled
    assert live_regions.region_for("TR", 40) == "Asia" and live_regions.region_for("EG", 60) == "Africa"
    # Europe stays Europe whatever the ping
    assert live_regions.region_for("GB", 200) == "Europe"
    assert live_regions.region_for("", None) is None


def test_region_roles_ping_fixes_windows_set_to_us(world):
    a, b, c = Member(world, "a"), Member(world, "b"), Member(world, "c")
    link(a, "111"); link(b, "222"); link(c, "333")
    # first run without pings (an old host): a and b get North America
    run(LI.sync_regions(world, feed(countries={"111": "US", "222": "US"})))
    assert [r.name for r in a.roles] == ["North America"]
    # host now sends pings: a is really in Europe, b really in America,
    # c has no country at all but plays on 30 ms
    f = feed(countries={"111": "US", "222": "US"}, pings={"111": 32, "222": 118, "333": 30})
    run(LI.sync_regions(world, f))
    assert [r.name for r in a.roles] == ["Europe"] and LI.conf()["region_granted"][str(a.id)] == "Europe"
    assert [r.name for r in b.roles] == ["North America"]
    assert [r.name for r in c.roles] == ["Europe"]


def test_region_role_given_by_hand_is_left_alone(world):
    a = Member(world, "a")
    europe = run(world.create_role("Europe")); a.roles.append(europe)
    assert run(LI.remove_region_role(a)) is False and europe in a.roles


def test_uk_time_summer_and_winter():
    summer = datetime.datetime(2026, 7, 1, 12, tzinfo=UTC)
    winter = datetime.datetime(2026, 12, 1, 12, tzinfo=UTC)
    assert LI.uk_now(summer).hour == 13 and LI.uk_now(winter).hour == 12
    # Sunday 4 Oct 2026 00:31 UK: next Friday 19:00 UK is 9 Oct 18:00 UTC
    now = datetime.datetime(2026, 10, 3, 23, 31, tzinfo=UTC)
    assert LI.next_uk_time(4, 19, now) == int(datetime.datetime(2026, 10, 9, 18, tzinfo=UTC).timestamp())
    # across the clock change on 25 Oct: Monday 26 Oct 19:00 UK is 19:00 UTC
    late = datetime.datetime(2026, 10, 24, 12, tzinfo=UTC)
    assert LI.next_uk_time(0, 19, late) == int(datetime.datetime(2026, 10, 26, 19, tzinfo=UTC).timestamp())


def test_picture_and_busiest_times():
    grid = feed()["hoursMondayFirstUk"]
    png = card.render(grid)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 2000
    best = card.best_windows(grid)
    assert [d for d, _h, _a in best] == [6, 5, 4] and all(h == 20 for _d, h, _a in best)
    assert card.has_numbers([[0] * 24] * 7) is False and card.has_numbers("junk") is False
    assert card.render([]) [:4] == b"\x89PNG"
    text = LI.graph_text(grid, datetime.datetime(2026, 10, 3, 23, 31, tzinfo=UTC))
    assert "Sundays" in text and text.count("<t:") == 6


def test_graph_posts_weekly(world, monkeypatch):
    run(LI.make_everything(world)); use_feed(monkeypatch, feed())
    cog = LI.LiveInfo(Bot(world))
    async def go():
        first = await cog.check_graph(world)
        second = await cog.check_graph(world)
        forced = await cog.check_graph(world, force=True)
        return first, second, forced
    assert run(go()) == (True, False, True)
    chan = world.get_channel(LI.conf()["graph_channel_id"])
    assert len(chan.messages) == 2 and chan.messages[0].deleted and not chan.messages[1].deleted


# ---------------------------------------------------------------- league

def team(tid, name, members, availability=()):
    return {"teamId": str(tid), "name": name, "tag": "T",
            "members": [{"steamId": s, "role": "member", "joinedAt": 1, "name": n} for s, n in members],
            "availability": list(availability)}


def league(world):
    return LG.League(Bot(world))


def test_team_gets_role_private_channel_and_ask(world, monkeypatch):
    a, b = Member(world, "a"), Member(world, "b")
    link(a, "111"); link(b, "222")
    f = feed(teams=[team(7, "Night Owls", [("111", "A"), ("222", "B"), ("333", "Carl")])])
    cog = league(world)
    result = run(cog.sync(world, f))
    assert result["teams"] == 1
    record = LG.conf()["teams"]["7"]
    role = world.get_role(record["role_id"]); chan = world.get_channel(record["channel_id"])
    assert role.name == "Team: Night Owls" and role in a.roles and role in b.roles
    assert chan.name == "night-owls" and chan.category.name == LG.CATEGORY_NAME
    assert chan.overwrites[world.default_role].view_channel is False
    assert chan.overwrites[role].view_channel is True
    ask = chan.messages[0]
    assert a.mention in ask.content and b.mention in ask.content and "when can you usually play" in ask.content
    assert isinstance(ask.kw["view"], LG.AskView)
    hours = chan.messages[1]
    assert "Not answered yet" in hours.content and "Carl" in hours.content and hours.pinned
    # a second run asks nobody again and posts nothing new
    run(cog.sync(world, f))
    assert len(chan.messages) == 2


def test_new_member_is_asked_when_they_join(world):
    a, b = Member(world, "a"), Member(world, "b")
    link(a, "111"); link(b, "222")
    cog = league(world)
    run(cog.sync(world, feed(teams=[team(7, "Owls", [("111", "A")])])))
    chan = world.get_channel(LG.conf()["teams"]["7"]["channel_id"])
    before = len(chan.messages)
    run(cog.sync(world, feed(teams=[team(7, "Owls", [("111", "A"), ("222", "B")])])))
    new = [m for m in chan.messages[before:] if "joined" in (m.content or "")]
    assert len(new) == 1 and b.mention in new[0].content and a.mention not in new[0].content


def test_unproven_link_gets_no_team_access(world):
    a = Member(world, "a"); link(a, "111", proven=False)
    run(league(world).sync(world, feed(teams=[team(7, "Owls", [("111", "A")])])))
    assert LG.conf()["teams"] == {} and a.roles == []


def test_old_launcher_link_counts_and_typed_link_is_named(world):
    old, typed = Member(world, "old"), Member(world, "typed")
    # made through the launcher before the proven mark existed
    storage.data["players"][str(old.id)] = {"steam_id": "111", "steam_name": "o", "cs_name": None,
                                           "discord_username": "old"}
    link(typed, "222", proven=False)
    run(league(world).sync(world, feed(teams=[team(7, "Owls", [("111", "Old"), ("222", "Typed")])])))
    record = LG.conf()["teams"]["7"]
    role = world.get_role(record["role_id"])
    assert role in old.roles and role not in typed.roles
    hours = world.get_channel(record["channel_id"]).messages[1].content
    assert "Typed (needs to reconnect)" in hours and "Disconnect, then Connect Discord" in hours


def test_leaving_team_takes_role_but_hand_given_role_stays(world):
    a, b, staff = Member(world, "a"), Member(world, "b"), Member(world, "staff")
    link(a, "111"); link(b, "222")
    cog = league(world)
    run(cog.sync(world, feed(teams=[team(7, "Owls", [("111", "A"), ("222", "B")])])))
    role = world.get_role(LG.conf()["teams"]["7"]["role_id"])
    staff.roles.append(role)
    run(cog.sync(world, feed(teams=[team(7, "Owls", [("111", "A")])])))
    assert role in a.roles and role not in b.roles and role in staff.roles


def test_rename_follows_the_launcher(world):
    a = Member(world, "a"); link(a, "111")
    cog = league(world)
    run(cog.sync(world, feed(teams=[team(7, "Owls", [("111", "A")])])))
    run(cog.sync(world, feed(teams=[team(7, "Night Hawks", [("111", "A")])])))
    record = LG.conf()["teams"]["7"]
    assert world.get_role(record["role_id"]).name == "Team: Night Hawks"
    assert world.get_channel(record["channel_id"]).name == "night-hawks"


def test_disbanded_team_removed_after_a_day_not_before(world, monkeypatch):
    a = Member(world, "a"); link(a, "111")
    cog = league(world)
    run(cog.sync(world, feed(teams=[team(7, "Owls", [("111", "A")])])))
    record = LG.conf()["teams"]["7"]; role_id, chan_id = record["role_id"], record["channel_id"]
    run(cog.sync(world, feed(teams=[])))
    assert world.get_role(role_id) is not None and world.get_channel(chan_id) is not None
    # host hiccup: nothing at all happens
    run(cog.sync(world, feed(teams=[], teamsKnown=False)))
    record["missing_since"] = time.time() - 25 * 3600
    result = run(cog.sync(world, feed(teams=[])))
    assert result["removed"] == 1 and world.get_role(role_id) is None and world.get_channel(chan_id) is None
    assert "7" not in LG.conf()["teams"]


def test_team_that_comes_back_is_kept(world):
    a = Member(world, "a"); link(a, "111")
    cog = league(world)
    f = feed(teams=[team(7, "Owls", [("111", "A")])])
    run(cog.sync(world, f)); run(cog.sync(world, feed(teams=[])))
    assert "missing_since" in LG.conf()["teams"]["7"]
    run(cog.sync(world, f))
    assert "missing_since" not in LG.conf()["teams"]["7"]


def test_many_teams_vanishing_at_once_is_held(world):
    members = [Member(world, f"m{i}") for i in range(3)]
    for i, m in enumerate(members): link(m, str(100 + i))
    cog = league(world)
    run(cog.sync(world, feed(teams=[team(i, f"Team {i}", [(str(100 + i), "x")]) for i in range(3)])))
    result = run(cog.sync(world, feed(teams=[])))
    assert result["held"] is True and len(LG.conf()["teams"]) == 3
    assert all("missing_since" not in r for r in LG.conf()["teams"].values())
    result = run(cog.sync(world, feed(teams=[]), force=True))
    assert result["removed"] == 3 and LG.conf()["teams"] == {}


def test_second_category_when_first_is_full(world, monkeypatch):
    monkeypatch.setattr(LG, "CHANNELS_PER_CATEGORY", 2)
    members = [Member(world, f"m{i}") for i in range(3)]
    for i, m in enumerate(members): link(m, str(100 + i))
    run(league(world).sync(world, feed(teams=[team(i, f"Team {i}", [(str(100 + i), "x")]) for i in range(3)])))
    names = [c.name for c in world.channels if c.kind == "category"]
    assert names == [LG.CATEGORY_NAME, LG.CATEGORY_NAME + " 2"]


def test_team_hours_and_windows():
    # Sunday 20:00 to 23:00 UTC for both; Monday 19:00 to 21:00 only for A
    a = LG.team_hour_set([{"day": 0, "start": 1200, "end": 1380}, {"day": 1, "start": 1140, "end": 1260}])
    b = LG.team_hour_set([{"day": 0, "start": 1200, "end": 1380}])
    assert a == {20, 21, 22, 43, 44} and LG.team_hour_set([{"day": 9, "start": 0, "end": 60}, {"x": 1}]) == set()
    now = datetime.datetime(2026, 10, 3, 23, 31, tzinfo=UTC)  # a Saturday night
    both = LG.upcoming_windows({"A": a, "B": b}, now)
    start = int(datetime.datetime(2026, 10, 4, 20, tzinfo=UTC).timestamp())
    assert both == [(start, start + 3 * 3600, ["A", "B"])]
    alone = LG.upcoming_windows({"A": a}, now, min_teams=1)
    assert len(alone) == 2 and alone[1][1] - alone[1][0] == 2 * 3600


def test_board_text(world):
    block = [{"day": 0, "start": 1200, "end": 1380}]
    teams = [team(1, "Owls", [], block), team(2, "@here Hawks", [], block), team(3, "Idle", [])]
    text = LG.board_text(teams, datetime.datetime(2026, 10, 3, 23, 31, tzinfo=UTC))
    assert "Owls" in text and "No hours set yet: Idle." in text and "@here" not in text
    assert "<t:" in text and len(text) < 4000
    empty = LG.board_text([team(3, "Idle", [])], datetime.datetime(2026, 10, 3, 23, 31, tzinfo=UTC))
    assert "No two teams" in empty


def test_board_text_always_fits_in_one_discord_message(world):
    """2 Nov 2026: with enough teams the board went over Discord's 2,000
    character limit and every update was refused."""
    every_day = [{"day": d, "start": h * 60, "end": h * 60 + 90} for d in range(7) for h in (12, 15, 18, 21)]
    teams = [team(i, f"Team Number {i} With A Long Name", [], every_day) for i in range(1, 36)]
    teams += [team(100 + i, f"Unset Team {i}", []) for i in range(1, 20)]
    text = LG.board_text(teams, datetime.datetime(2026, 11, 2, 20, 0, tzinfo=UTC))
    assert len(text) <= 2000
    assert "more teams" in text and "more later in the week" in text
    assert text.endswith("set-roles channel.")  # the how-to lines are never the ones cut


def test_board_posts_once_then_edits(world):
    a = Member(world, "a"); link(a, "111")
    cog = league(world)
    f = feed(teams=[team(7, "Owls", [("111", "A")], [{"day": 0, "start": 1200, "end": 1380}])])
    run(cog.sync(world, f))
    assert run(cog.update_board(world, f)) is True and run(cog.update_board(world, f)) is False
    board = world.get_channel(LG.conf()["board_channel_id"])
    assert board.name == "league-times" and len(board.messages) == 1


def test_player_hours_text():
    today = datetime.datetime(2026, 10, 4, 15, tzinfo=UTC)
    text = LG.player_hours_text({"days": [4, 0, 2], "from": 19, "to": 23, "utc_offset": 1}, today)
    start = int(datetime.datetime(2026, 10, 4, 18, tzinfo=UTC).timestamp())
    assert text == f"Mon, Wed, Fri, <t:{start}:t> to <t:{start + 4 * 3600}:t>"
    late = LG.player_hours_text({"days": [5], "from": 22, "to": 2, "utc_offset": -5}, today)
    start = int(datetime.datetime(2026, 10, 5, 3, tzinfo=UTC).timestamp())
    assert late == f"Sat, <t:{start}:t> to <t:{start + 4 * 3600}:t>"


def test_saved_hours_show_in_team_message(world):
    a = Member(world, "a"); link(a, "111")
    cog = league(world)
    f = feed(teams=[team(7, "Owls", [("111", "A")])])
    run(cog.sync(world, f))
    LG.conf()["player_hours"][str(a.id)] = {"days": [0], "from": 19, "to": 22, "utc_offset": 0}
    run(cog.sync(world, f))
    chan = world.get_channel(LG.conf()["teams"]["7"]["channel_id"])
    assert len(chan.messages) == 2 and "Mon, <t:" in chan.messages[1].content
    assert "Not answered yet" not in chan.messages[1].content


def test_hours_form_fits_discord_limits(world):
    async def build(): return LG.HoursForm(None, {"days": [0], "from": 19, "to": 22, "utc_offset": 1})
    form = run(build())
    selects = [c for c in form.children if isinstance(c, discord.ui.Select)]
    assert len(form.children) == 5 and all(len(s.options) <= 25 for s in selects)
    assert len(selects[3].options) == 25 and all(len(o.description or "") <= 100 for o in selects[3].options)


def test_search_ping_once_then_gap(world, monkeypatch):
    run(LI.make_everything(world)); run(SR.ensure_role(world, "league"))
    cog = league(world)
    searching = feed(); searching["now"]["teamsSearching"] = [{"teamId": "7", "name": "Owls"}]
    assert run(cog.search_pings(world, searching)) == 1
    assert run(cog.search_pings(world, searching)) == 0          # still searching: no second ping
    assert run(cog.search_pings(world, feed())) == 0             # stopped
    assert run(cog.search_pings(world, searching)) == 0          # started again inside 30 minutes
    LG.conf()["last_ping"]["7"] = time.time() - 31 * 60
    run(cog.search_pings(world, feed()))
    assert run(cog.search_pings(world, searching)) == 1
    alerts = world.get_channel(LI.conf()["alerts_channel_id"])
    assert len(alerts.messages) == 2 and SR.role_for(world, "league").mention in alerts.messages[0].content


def test_names_and_slugs():
    assert LG.channel_slug("Night Owls!!", "7") == "night-owls" and LG.channel_slug("★★", "7") == "team-7"
    assert LG.role_name("  Admin  ") == "Team: Admin"
    assert "@everyone" not in LI.clean_name("@everyone") and LI.clean_name("") == "Someone"
