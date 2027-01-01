"""11 Dec 2026: ban appeals sent from the website become staff tickets
(cogs/ban_appeals.py). Driven with a stand-in Discord server and a stand-in
database API, so no real Discord or website is needed."""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord  # noqa: E402

import storage  # noqa: E402
from cogs import ban_appeals as A  # noqa: E402
from cogs import feedback, tickets  # noqa: E402
from cogs import ticket_categories, ticket_close, ticket_forms, ticket_open, ticket_rating, ticket_rating_dm  # noqa: E402

STAFF_ROLE_ID = 555000111
STEAM = "76561198000000302"


class FakeRole:
    def __init__(self, role_id):
        self.id = role_id
        self.mention = f"<@&{role_id}>"


STAFF_ROLE = FakeRole(STAFF_ROLE_ID)


class FakeMember:
    def __init__(self, member_id, staff=False):
        self.id = member_id
        self.roles = [STAFF_ROLE] if staff else []
        self.guild_permissions = types.SimpleNamespace(administrator=False)
        self.mention = f"<@{member_id}>"
        self.display_name = f"member{member_id}"
        self.bot = False
        self.dms = []
        self.dms_closed = False

    async def send(self, text, **kwargs):
        if self.dms_closed:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "closed")
        self.dms.append(text)

    def __str__(self):
        return f"member{self.id}"


class FakeChannel:
    _next = 9000

    def __init__(self, name, overwrites):
        FakeChannel._next += 1
        self.id = FakeChannel._next
        self.name = name
        self.overwrites = overwrites
        self.mention = f"<#{self.id}>"
        self.sent = []

    async def send(self, content=None, embed=None, view=None, allowed_mentions=None):
        self.sent.append({"content": content, "embed": embed, "view": view})
        return types.SimpleNamespace(id=len(self.sent))


class FakeGuild:
    def __init__(self, members=()):
        self.id = 9
        self.owner_id = 1
        self.members = {m.id: m for m in members}
        self.channels = {}
        self.default_role = FakeRole(9)
        self.me = FakeMember(777)
        self.refuse = False

    def get_member(self, member_id):
        return self.members.get(member_id)

    def get_role(self, role_id):
        return STAFF_ROLE if role_id == STAFF_ROLE_ID else None

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    async def create_text_channel(self, name, category=None, overwrites=None, reason=None):
        if self.refuse:
            raise discord.HTTPException(types.SimpleNamespace(status=400, reason="Bad"), "no")
        channel = FakeChannel(name, overwrites)
        self.channels[channel.id] = channel
        return channel


class FakeApi:
    def __init__(self, appeals):
        self.appeals = appeals
        self.calls = []
        self.fail_mark = False
        self.decided = {}
        self.done = set()
        self.facts = None   # appealFacts answer; None = an older website without it
        self.facts_down = False   # appealFacts fails for another reason (website down)

    async def __call__(self, method, *args):
        self.calls.append((method, args))
        if method == "listNewAppeals":
            return [a for a in self.appeals if a["id"] not in self.done]
        if method == "markAppealTicket":
            if self.fail_mark:
                raise A.ApiError("could not reach the database API")
            self.done.add(args[0])
            return {"updated": True}
        if method == "decideAppeal":
            appeal_id, decision = args
            if appeal_id in self.decided:
                return {"updated": False, "status": self.decided[appeal_id], "steamId": STEAM}
            self.decided[appeal_id] = decision["decision"]
            return {"updated": True, "status": decision["decision"], "steamId": STEAM}
        if method == "appealFacts":
            if self.facts_down:
                raise A.ApiError("the database API answered 503 (no detail)")
            if self.facts is None:
                raise A.OlderApi("the database API on the VPS is older than the bot")
            return self.facts
        raise AssertionError(method)


def appeal(appeal_id=41, answer="I was not cheating. My brother used my PC that evening and I removed his account."):
    return {"id": appeal_id, "steamId": STEAM, "steamName": "Appeal Tester", "banId": "7",
            "banReason": "Cheating", "discordName": "typed_name", "answer": answer, "extra": "",
            "createdAt": 1797000000,
            "activeBans": [{"banId": "7", "reason": "Cheating", "scope": "all", "createdAt": 1796000000, "expiresAt": 0}],
            "earlierAppeals": {"accepted": 0, "denied": 1, "other": 0}}


def setup(monkeypatch, guild, api):
    storage.data["players"].clear()
    storage.data["open_tickets"].clear()
    storage.data.pop("ban_appeals", None)
    storage.data["ticket_count"] = 41
    storage.data["players"]["100"] = {"steam_id": STEAM, "steam_link_verified": True}   # proven
    storage.data["players"]["200"] = {"steam_id": STEAM, "steam_link_verified": False}  # typed
    config = storage.data.setdefault("config", {})
    monkeypatch.setitem(config, "staff_role_id", STAFF_ROLE_ID)
    monkeypatch.setitem(config, "category_id", None)
    monkeypatch.setattr(A, "save_data", lambda _data: None)
    for part in (tickets, ticket_open, ticket_close, ticket_categories, ticket_rating, ticket_rating_dm, ticket_forms):
        monkeypatch.setattr(part, "save_data", lambda _data: None)

    async def no_log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(A, "send_log", no_log)
    monkeypatch.setattr(A, "call_api", api)
    staff_channel = FakeChannel("staff-notifications", {})
    monkeypatch.setattr(feedback, "find_staff_channel", lambda _guild: staff_channel)
    return A.BanAppeals(types.SimpleNamespace(guilds=[guild])), staff_channel


def test_a_new_appeal_opens_one_staff_ticket(monkeypatch):
    linked = FakeMember(100)
    typed = FakeMember(200)
    guild = FakeGuild(members=[linked, typed])
    api = FakeApi([appeal()])
    cog, _ = setup(monkeypatch, guild, api)

    assert asyncio.run(cog.check_once()) == [41]
    assert len(guild.channels) == 1
    channel = next(iter(guild.channels.values()))
    assert channel.name == "appeal-0042"
    # Hidden from everyone, open to staff and the PROVEN linked player only.
    assert channel.overwrites[guild.default_role].view_channel is False
    assert STAFF_ROLE in channel.overwrites and linked in channel.overwrites
    assert typed not in channel.overwrites
    first = channel.sent[0]
    assert STAFF_ROLE.mention in first["content"] and linked.mention in first["content"]
    fields = {f.name: f.value for f in first["embed"].fields}
    assert "brother used my PC" in fields["Why the ban should be lifted"]
    # Escaped, so a typed name can't format the card (or ping anyone).
    assert "typed\\_name (not checked)" == fields["Discord name they typed"]
    assert "1 turned down" == fields["Earlier appeals"]
    ids = [c.custom_id for c in first["view"].children]
    assert ids == ["csappeal:accept:41", "csappeal:deny:41", "close_ticket_button"]
    # The ticket is a real ticket (Close Ticket, transcript) with no star rating.
    record = storage.data["open_tickets"][str(channel.id)]
    assert record["kind"] == "appeal" and record["staff_ticket"] is True and record["appeal_id"] == 41
    assert ("markAppealTicket", (41, str(channel.id))) in api.calls


def test_never_two_tickets_even_when_the_website_cant_be_told(monkeypatch):
    guild = FakeGuild()
    api = FakeApi([appeal()])
    api.fail_mark = True
    cog, _ = setup(monkeypatch, guild, api)
    assert asyncio.run(cog.check_once()) == []
    assert asyncio.run(cog.check_once()) == []
    assert len(guild.channels) == 1, "the second check only retried telling the website"
    api.fail_mark = False
    assert asyncio.run(cog.check_once()) == [41]
    assert len(guild.channels) == 1
    # No linked player: the ticket is staff only and the bot stands in as its owner.
    channel = next(iter(guild.channels.values()))
    assert storage.data["open_tickets"][str(channel.id)]["user_id"] == guild.me.id
    fields = {f.name: f.value for f in channel.sent[0]["embed"].fields}
    assert fields["Linked Discord (proven)"] == "None in this server"


def test_a_refused_channel_gives_the_ticket_number_back(monkeypatch):
    guild = FakeGuild()
    guild.refuse = True
    api = FakeApi([appeal()])
    cog, _ = setup(monkeypatch, guild, api)
    assert asyncio.run(cog.check_once()) == []
    assert storage.data["ticket_count"] == 41
    assert not any(method == "markAppealTicket" for method, _ in api.calls)


def test_database_problems_are_told_to_staff_once(monkeypatch):
    guild = FakeGuild()

    async def broken(method, *args):
        raise A.ApiError("the database needs sql/migrations/ban_appeals.sql run on it")

    cog, staff_channel = setup(monkeypatch, guild, broken)
    asyncio.run(cog.check_once())
    asyncio.run(cog.check_once())
    assert len(staff_channel.sent) == 1 and "ban_appeals.sql" in staff_channel.sent[0]["content"]


def test_long_answers_are_split_not_cut(monkeypatch):
    long_answer = "word " * 380
    embed = A.appeal_embed(appeal(answer=long_answer), 42, None)
    fields = {f.name: f.value for f in embed.fields}
    assert len(fields["Why the ban should be lifted"]) == 1024
    assert "(continued)" in fields
    assert len(embed) < 6000


def test_buttons_and_forms_are_read_from_their_ids():
    assert A.parse_button("csappeal:accept:12") == ("accept", 12)
    assert A.parse_button("csappeal:deny:7") == ("deny", 7)
    assert A.parse_button("csappeal:form:deny:7") is None
    assert A.parse_button("csappeal:ban:7") is None
    assert A.parse_form("csappeal:form:deny:7") == ("deny", 7)
    assert A.parse_form("csappeal:form:accept:x") is None


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.modal = None
        self.deferred = False

    async def send_message(self, text, ephemeral=False):
        self.messages.append(text)

    async def send_modal(self, modal):
        self.modal = modal

    async def defer(self, ephemeral=False, thinking=False):
        self.deferred = True


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, text, ephemeral=False, view=None):
        self.messages.append(text)
        self.view = view


class FakeMessage:
    def __init__(self, embed):
        self.embeds = [embed]
        self.edits = []

    async def edit(self, embed=None, view=None):
        self.edits.append((embed, view))


def interaction(guild, user, kind, custom_id, reply=None, channel=None, message=None):
    data = {"custom_id": custom_id}
    if reply is not None:
        data["components"] = [{"components": [{"custom_id": "reply", "value": reply}]}]
    return types.SimpleNamespace(
        type=kind, data=data, guild=guild, user=user, channel=channel, message=message,
        response=FakeResponse(), followup=FakeFollowup())


def test_only_staff_can_answer_and_the_answer_is_saved_once(monkeypatch):
    staff = FakeMember(5, staff=True)
    player = FakeMember(100)
    guild = FakeGuild(members=[staff, player])
    api = FakeApi([appeal()])
    cog, _ = setup(monkeypatch, guild, api)
    asyncio.run(cog.check_once())
    channel = next(iter(guild.channels.values()))
    message = FakeMessage(channel.sent[0]["embed"])

    # A player pressing Deny is turned away.
    press = interaction(guild, player, discord.InteractionType.component, "csappeal:deny:41")
    asyncio.run(cog.on_interaction(press))
    assert press.response.modal is None and "Only staff" in press.response.messages[0]

    # Staff get the form.
    press = interaction(guild, staff, discord.InteractionType.component, "csappeal:deny:41")
    asyncio.run(cog.on_interaction(press))
    assert press.response.modal is not None and press.response.modal.custom_id == "csappeal:form:deny:41"

    # The sent form is saved, the buttons grey out and the player gets a DM.
    sent = interaction(guild, staff, discord.InteractionType.modal_submit, "csappeal:form:deny:41",
                       reply="The demo from 3 December\nshows a wallhack.", channel=channel, message=message)
    asyncio.run(cog.on_interaction(sent))
    method, args = [c for c in api.calls if c[0] == "decideAppeal"][0]
    assert args[0] == 41 and args[1]["decision"] == "denied"
    assert args[1]["reply"] == "The demo from 3 December\nshows a wallhack."
    assert all(c.disabled for c in message.edits[-1][1].children[:2])
    assert "turned down" in channel.sent[-1]["content"]
    assert len(player.dms) == 1 and "turned down" in player.dms[0]
    assert "DM" in sent.followup.messages[-1]

    # A second answer changes nothing (the website says it was denied: nothing is lifted).
    storage.data["players"]["5"] = {"steam_id": "76561198000000999", "steam_link_verified": True}
    api.facts = {"steamId": STEAM, "createdAt": 1797000000, "status": "denied"}
    again = interaction(guild, staff, discord.InteractionType.modal_submit, "csappeal:form:accept:41",
                        reply="Actually fine.", channel=channel, message=message)
    asyncio.run(cog.on_interaction(again))
    assert "already denied" in again.followup.messages[-1]
    assert len(player.dms) == 1


OLD_HOST = (False, {"ok": False, "error": "not_found"}, "not_found")


STAFF_PROVEN = {"steam_id": "76561198000000999", "steam_link_verified": True}


def _accept(monkeypatch, host_answer, check_answer=OLD_HOST, form="accept", drop_ticket=False, facts=None,
            player=None, staff_link=STAFF_PROVEN, api_out=None):
    """Accept appeal 41 with a stand-in host. Returns (channel, sent, host calls).
    check_answer is what the host says to "is there a newer ban?": by default
    an older host that does not know the question."""
    staff = FakeMember(5, staff=True)
    guild = FakeGuild(members=[staff] + ([player] if player else []))
    api = FakeApi([appeal()])
    api.facts = facts
    cog, _ = setup(monkeypatch, guild, api)
    if staff_link is not None:
        storage.data["players"]["5"] = dict(staff_link)
    if api_out is not None:
        api_out.append(api)
    calls = []

    async def fake_host(method, path, payload=None):
        calls.append((method, path, payload))
        return check_answer if path == "appeal-lift/check" else host_answer

    monkeypatch.setattr(A.host_api, "call", fake_host)
    asyncio.run(cog.check_once())
    if drop_ticket:
        storage.data["open_tickets"].clear()   # an old ticket, or a lost data file
    channel = next(iter(guild.channels.values()))
    sent = interaction(guild, staff, discord.InteractionType.modal_submit, f"csappeal:form:{form}:41",
                       reply="We checked the demo. Sorry about this.", channel=channel,
                       message=FakeMessage(channel.sent[0]["embed"]))
    asyncio.run(cog.on_interaction(sent))
    return channel, sent, calls


def test_accepting_lifts_the_ban_through_the_host(monkeypatch):
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""))
    assert [c[1] for c in calls] == ["appeal-lift/check", "appeal-lift"]
    assert calls[0][2] == {"steamId": STEAM, "appealSentAt": 1797000000}
    method, path, payload = calls[1]
    assert payload["appealSentAt"] == 1797000000 and payload["liftNewer"] is False
    assert method == "POST" and path == "appeal-lift"
    assert payload["steamId"] == STEAM and payload["appealId"] == 41
    assert payload["staffSteamId"] == "76561198000000999" and payload["staffName"] == "member5"
    assert payload["reply"] == "We checked the demo. Sorry about this."
    assert "ban has been lifted" in channel.sent[-1]["content"]
    assert "on the appeal page." in sent.followup.messages[-1]   # no linked player in the server, so no DM


def _saved(apis):
    return [c for c in apis[0].calls if c[0] == "decideAppeal"]


def test_accepting_when_the_host_cannot_lift_saves_nothing(monkeypatch):
    """23 Dec 2026 review: the appeal is only saved once the host really lifted."""
    apis = []
    channel, sent, calls = _accept(monkeypatch, (False, {}, "Couldn't reach the host just now. Try again in a minute."),
                                   api_out=apis)
    assert len(calls) == 2 and _saved(apis) == []
    assert "Nothing was saved; the appeal is still open" in sent.followup.messages[-1]
    assert "Couldn't reach the host" in sent.followup.messages[-1]
    assert len(channel.sent) == 1                                   # nothing posted in the ticket


def test_the_new_host_refusing_an_own_ban_lift_saves_nothing(monkeypatch):
    apis = []
    refused = (False, {"ok": False, "error": "You can't decide about your own account."},
               "You can't decide about your own account.")
    channel, sent, calls = _accept(monkeypatch, refused, api_out=apis)
    assert _saved(apis) == [] and "own account" in sent.followup.messages[-1]
    assert "still open" in sent.followup.messages[-1]


def test_nobody_accepts_their_own_appeal_even_with_an_old_host(monkeypatch):
    apis = []
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""),
                                   staff_link={"steam_id": STEAM, "steam_link_verified": True}, api_out=apis)
    assert calls == [] and _saved(apis) == []
    assert "your own appeal" in sent.followup.messages[-1]


def test_staff_without_a_proven_link_cannot_accept(monkeypatch):
    for link in (None, {"steam_id": "76561198000000999", "steam_link_verified": False}):
        apis = []
        channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""), staff_link=link,
                                       api_out=apis)
        assert calls == [] and _saved(apis) == []
        assert "not linked" in sent.followup.messages[-1] and "another staff member" in sent.followup.messages[-1]


def test_an_appeal_already_decided_on_the_website_lifts_nothing(monkeypatch):
    apis = []
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""),
                                   facts={"steamId": STEAM, "createdAt": 1797000000, "status": "denied"}, api_out=apis)
    assert [c[1] for c in calls] == ["appeal-lift/check"] and _saved(apis) == []
    assert "already denied" in sent.followup.messages[-1]


def test_lifted_but_not_saved_says_so(monkeypatch):
    apis = []
    original = FakeApi.__call__

    async def failing(self, method, *args):
        if method == "decideAppeal" and not getattr(self, "let_save", False):
            raise A.ApiError("could not reach the database API")
        return await original(self, method, *args)

    monkeypatch.setattr(FakeApi, "__call__", failing)
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""), api_out=apis)
    assert "The ban WAS lifted" in sent.followup.messages[-1] and "Press Accept again" in sent.followup.messages[-1]


def test_accepting_when_the_ban_was_already_gone(monkeypatch):
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": False}, ""))
    assert "nothing to lift" in channel.sent[-1]["content"]


def test_denying_never_asks_the_host(monkeypatch):
    staff = FakeMember(5, staff=True)
    guild = FakeGuild(members=[staff])
    api = FakeApi([appeal()])
    cog, _ = setup(monkeypatch, guild, api)
    calls = []

    async def fake_host(method, path, payload=None):
        calls.append(path)
        return True, {"ok": True, "lifted": True}, ""

    monkeypatch.setattr(A.host_api, "call", fake_host)
    asyncio.run(cog.check_once())
    channel = next(iter(guild.channels.values()))
    sent = interaction(guild, staff, discord.InteractionType.modal_submit, "csappeal:form:deny:41",
                       reply="The demo shows a wallhack.", channel=channel,
                       message=FakeMessage(channel.sent[0]["embed"]))
    asyncio.run(cog.on_interaction(sent))
    assert calls == []


def test_close_ticket_on_an_appeal_opens_the_close_form(monkeypatch):
    """17 Dec 2026: the appeal message's own Close Ticket button did nothing.
    discord.py remembers a sent view for its message and looks there before
    the lasting TicketCloseView, so a plain button with no callback swallowed
    the press. Both the open and the decided appeal message must open the
    close form."""
    asked = []

    async def fake_ask_to_close(interaction):
        asked.append(interaction)

    monkeypatch.setattr(tickets, "ask_to_close", fake_ask_to_close)
    for decided in (False, True):
        view = A.appeal_view(42, decided=decided)
        close = [item for item in view.children if getattr(item, "custom_id", None) == "close_ticket_button"]
        assert len(close) == 1
        assert not close[0].disabled
        press = object()
        asyncio.run(close[0].callback(press))
        assert asked[-1] is press
    assert len(asked) == 2



NEWER = {"reason": "Cheating: aimbot", "createdAt": 1797500000, "expiresAt": 0, "scope": "all"}


def test_accept_stops_and_shows_a_ban_newer_than_the_appeal(monkeypatch):
    """22 Dec 2026 review: Accept lifts every ban, so a newer ban must stop it."""
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""),
                                   check_answer=(True, {"ok": True, "banned": True, "newerBan": NEWER}, ""))
    assert [c[1] for c in calls] == ["appeal-lift/check"]          # nothing lifted
    assert "Nothing was saved" in sent.followup.messages[-1] and "aimbot" in sent.followup.messages[-1]
    assert sent.followup.view.children[0].custom_id == "csappeal:acceptall:41"
    assert A.parse_button("csappeal:acceptall:41") == ("acceptall", 41)
    assert len(channel.sent) == 1                                   # only the ticket's first message


def test_the_second_clear_press_lifts_the_newer_ban_too(monkeypatch):
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""),
                                   check_answer=(True, {"ok": True, "banned": True, "newerBan": NEWER}, ""),
                                   form="acceptall")
    assert [c[1] for c in calls] == ["appeal-lift"]
    assert calls[0][2]["liftNewer"] is True
    assert "ban has been lifted" in channel.sent[-1]["content"]


def test_a_newer_ban_the_host_finds_itself_is_kept_and_nothing_saved(monkeypatch):
    apis = []
    stop = (False, {"ok": False, "error": "newer_ban", "newerBan": NEWER}, "newer_ban")
    channel, sent, calls = _accept(monkeypatch, stop, check_answer=(True, {"ok": True, "banned": True}, ""),
                                   api_out=apis)
    assert _saved(apis) == [] and "aimbot" in sent.followup.messages[-1]
    assert sent.followup.view.children[0].custom_id == "csappeal:acceptall:41"
    assert len(channel.sent) == 1


def test_every_accept_form_says_it_lifts_every_ban():
    for action in ("accept", "acceptall"):
        form = A.DecisionModal(action, 41)
        assert "every ban" in form.reply.placeholder or "newer ban" in form.title
        assert len(form.title) <= 45 and len(form.reply.placeholder) <= 100
    assert "every ban" in A.DecisionModal("accept", 41).title


# 23 Dec 2026 review: with no saved ticket the bot sent no date, so the newer
# ban check was skipped and a newer ban could be lifted.
def test_with_no_saved_ticket_the_website_date_is_used(monkeypatch):
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""), drop_ticket=True,
                                   facts={"steamId": STEAM, "createdAt": 1797000000, "status": "open"},
                                   check_answer=(True, {"ok": True, "banned": True, "newerBan": NEWER}, ""))
    assert [c[1] for c in calls] == ["appeal-lift/check"]          # the check ran, nothing lifted
    assert calls[0][2] == {"steamId": STEAM, "appealSentAt": 1797000000}
    assert "Nothing was saved" in sent.followup.messages[-1]


def test_with_no_date_anywhere_nothing_is_lifted_by_itself(monkeypatch):
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""), drop_ticket=True,
                                   facts={"steamId": STEAM, "createdAt": 0, "status": "open"})
    assert calls == []                                              # the host was never asked to lift
    assert "No ban was lifted by itself" in channel.sent[-1]["content"]
    assert "admin launcher" in channel.sent[-1]["content"]


def test_when_nobody_can_say_whose_appeal_it_is_accept_is_not_allowed(monkeypatch):
    apis = []
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""), drop_ticket=True,
                                   api_out=apis)
    assert calls == [] and _saved(apis) == []
    assert "whose appeal" in sent.followup.messages[-1]


def test_the_player_is_told_nothing_while_a_newer_ban_keeps_the_appeal_open(monkeypatch):
    stop = (False, {"ok": False, "error": "newer_ban", "newerBan": NEWER}, "newer_ban")
    player = FakeMember(100)
    _accept(monkeypatch, stop, check_answer=(True, {"ok": True, "banned": True}, ""), player=player)
    assert player.dms == []


def test_the_player_is_told_when_the_ban_was_lifted(monkeypatch):
    player = FakeMember(100)
    _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""), player=player)
    assert "Your ban has been lifted." in player.dms[0]


def _accept_with_website_down(monkeypatch, decided_before=None, save_down=False):
    apis = []
    original = FakeApi.__call__

    async def down(self, method, *args):
        if method == "decideAppeal" and save_down:
            raise A.ApiError("the database API answered 503 (no detail)")
        return await original(self, method, *args)

    monkeypatch.setattr(FakeApi, "__call__", down)
    real_init = FakeApi.__init__

    def init(self, appeals):
        real_init(self, appeals)
        self.facts_down = True
        if decided_before:
            self.decided[41] = decided_before

    monkeypatch.setattr(FakeApi, "__init__", init)
    return _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""), api_out=apis), apis


def test_website_down_and_already_denied_lifts_nothing(monkeypatch):
    """Review 23 Dec 2026: a denied player must never be unbanned because the
    website could not answer the status question."""
    (channel, sent, calls), apis = _accept_with_website_down(monkeypatch, decided_before="denied")
    assert "appeal-lift" not in [c[1] for c in calls]
    assert "Nothing was saved or lifted" in sent.followup.messages[-1] and "503" in sent.followup.messages[-1]


def test_website_down_for_both_questions_lifts_nothing(monkeypatch):
    (channel, sent, calls), apis = _accept_with_website_down(monkeypatch, save_down=True)
    assert "appeal-lift" not in [c[1] for c in calls] and _saved(apis) == []
    assert "Try again in a minute" in sent.followup.messages[-1]


def test_an_older_website_without_the_question_still_carries_on(monkeypatch):
    channel, sent, calls = _accept(monkeypatch, (True, {"ok": True, "lifted": True}, ""))
    assert [c[1] for c in calls] == ["appeal-lift/check", "appeal-lift"]
