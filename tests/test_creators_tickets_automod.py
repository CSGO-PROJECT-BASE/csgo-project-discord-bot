"""1 Oct 2026. Stand-in server tests for:
  - tickets: the 50-channels-in-a-category limit (a second category is made),
    tickets whose channel was deleted by hand, Discord refusing a channel
  - creators: the yes/no answers, the code request form and the ticket it opens
  - automod: a spam mute that ends by itself, also after a restart
"""
import asyncio, itertools, os, sys, time, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord
import pytest

import storage
from cogs import tickets as T, ticket_categories
from cogs import creators as C
from cogs import automod as A

_ids = itertools.count(5000)


class Role:
    def __init__(self, name):
        self.id = next(_ids); self.name = name; self.mention = f"@{name}"
    def __hash__(self): return self.id
    def __eq__(self, o): return getattr(o, "id", None) == self.id
    def __str__(self): return self.name


class Chan:
    def __init__(self, guild, name, overwrites=None, category=None, kind="text"):
        self.guild, self.id, self.name, self.category, self.kind = guild, next(_ids), name, category, kind
        self.overwrites = dict(overwrites or {})
        self.sent = []; self.mention = f"<#{self.id}>"; self.position = 0; self.deleted = False
    @property
    def channels(self):
        return [c for c in self.guild.channels if c.category is self]
    def overwrites_for(self, target):
        o = self.overwrites.get(target)
        return discord.PermissionOverwrite(**dict(o)) if o else discord.PermissionOverwrite()
    async def set_permissions(self, target, *, overwrite=discord.utils.MISSING, reason=None, **perms):
        if self.guild.forbid_permissions:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        if overwrite is None:
            self.overwrites.pop(target, None)
        elif overwrite is not discord.utils.MISSING:
            self.overwrites[target] = overwrite
        else:
            current = self.overwrites_for(target); current.update(**perms); self.overwrites[target] = current
    async def send(self, content=None, embed=None, view=None, **kw):
        self.sent.append(types.SimpleNamespace(content=content, embed=embed, view=view))
        return types.SimpleNamespace(id=next(_ids))
    async def delete(self, reason=None):
        self.deleted = True; self.guild.channels.remove(self)
    async def edit(self, **kw):
        self.position = kw.get("position", self.position)
    def get_partial_message(self, mid):
        async def delete(): pass
        return types.SimpleNamespace(delete=delete)


class Member:
    def __init__(self, guild, name="player"):
        self.id = next(_ids); self.bot = False; self.roles = []; self.guild = guild; self.name = name
        self.mention = f"<@{self.id}>"; self.dms = []
        self.guild_permissions = discord.Permissions.none()
    def __hash__(self): return self.id
    def __eq__(self, o): return getattr(o, "id", None) == self.id
    def __str__(self): return self.name
    async def send(self, text=None, **kw): self.dms.append(text)


class Guild:
    def __init__(self):
        self.id = next(_ids); self.name = "CS:GO Project"
        self.default_role = Role("@everyone"); self.staff = Role("Staff"); self.verified = Role("Verified")
        self.roles = [self.default_role, self.staff, self.verified]
        self.channels = []; self.members = []
        self.me = Member(self, "bot")
        self.refuse_next = 0          # how many channel creations Discord refuses
        self.forbid_permissions = False
        self.tickets = self.mk("Tickets", kind="category",
                               overwrites={self.default_role: discord.PermissionOverwrite(view_channel=False)})
    def mk(self, name, overwrites=None, category=None, kind="text"):
        c = Chan(self, name, overwrites, category, kind); self.channels.append(c); return c
    def member(self, name="player", verified=True):
        m = Member(self, name); self.members.append(m)
        if verified: m.roles.append(self.verified)
        return m
    def get_role(self, i): return next((r for r in self.roles if r.id == i), None)
    def get_channel(self, i): return next((c for c in self.channels if c.id == i), None)
    def get_member(self, i): return next((m for m in self.members if m.id == i), None)
    async def create_text_channel(self, name, category=None, overwrites=None, reason=None, topic=None):
        if self.refuse_next:
            self.refuse_next -= 1
            raise discord.HTTPException(types.SimpleNamespace(status=400, reason="Bad Request"),
                                        {"code": 50035, "message": "Maximum number of channels in category reached (50)"})
        if category is not None and len(category.channels) >= 50:
            raise discord.HTTPException(types.SimpleNamespace(status=400, reason="Bad Request"),
                                        {"code": 50035, "message": "Maximum number of channels in category reached (50)"})
        return self.mk(name, overwrites, category)
    async def create_category(self, name, overwrites=None, reason=None):
        return self.mk(name, overwrites, kind="category")


@pytest.fixture
def guild():
    d = storage.data
    d["open_tickets"].clear(); d["ticket_count"] = 0
    g = Guild()
    d["config"].update({"category_id": g.tickets.id, "staff_role_id": g.staff.id, "overflow_category_ids": [],
                        "ticket_log_channel_id": None, "moderation_log_channel_id": None})
    d["verification"]["config"]["verified_role_id"] = g.verified.id
    d["creators"]["config"].update({"channel_id": None, "panel_message_id": None, "auto_made": False})
    d["creators"]["answers"].clear(); d["players"].clear()
    d["automod"].update({"enabled": True, "spam_enabled": True, "spam_message_threshold": 3,
                         "spam_interval_seconds": 5, "spam_mute_minutes": 30, "spam_mutes": [],
                         "banned_words": [], "block_invites": False, "exempt_role_ids": []})
    return g


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- tickets

def test_ticket_opens_and_second_one_is_refused(guild):
    m = guild.member()
    channel, number = run(T.open_ticket(guild, m))
    assert channel.name == "ticket-0001" and channel.category is guild.tickets and number == 1
    assert storage.data["open_tickets"][str(channel.id)]["kind"] == "support"
    assert m in channel.overwrites and guild.staff in channel.overwrites
    with pytest.raises(T.TicketError) as refused:
        run(T.open_ticket(guild, m))
    assert refused.value.channel is channel
    assert storage.data["ticket_count"] == 1


def test_51st_ticket_goes_in_a_second_category(guild):
    members = [guild.member(f"p{i}") for i in range(103)]
    for m in members[:50]:
        run(T.open_ticket(guild, m))
    assert len(guild.tickets.channels) == 50
    channel, number = run(T.open_ticket(guild, members[50]))
    assert number == 51
    assert channel.category is not guild.tickets and channel.category.name == "Tickets 2"
    # the new category copies the permissions of the first
    assert guild.default_role in channel.category.overwrites
    assert storage.data["config"]["overflow_category_ids"] == [channel.category.id]
    for m in members[51:101]:
        run(T.open_ticket(guild, m))
    third, _ = run(T.open_ticket(guild, members[101]))
    assert third.category.name == "Tickets 3"
    assert len(storage.data["open_tickets"]) == 102


def test_empty_extra_category_is_removed(guild):
    members = [guild.member(f"p{i}") for i in range(51)]
    for m in members:
        run(T.open_ticket(guild, m))
    extra = guild.get_channel(storage.data["config"]["overflow_category_ids"][0])
    run(extra.channels[0].delete())
    run(ticket_categories._remove_empty_extra_categories(guild))
    assert extra.deleted and storage.data["config"]["overflow_category_ids"] == []


def test_ticket_whose_channel_was_deleted_by_hand_does_not_block(guild):
    m = guild.member()
    channel, _ = run(T.open_ticket(guild, m))
    guild.channels.remove(channel)  # deleted by hand, never closed
    again, number = run(T.open_ticket(guild, m))
    assert number == 2 and str(channel.id) not in storage.data["open_tickets"]


def test_refused_channel_falls_back_then_reports(guild):
    m = guild.member()
    guild.refuse_next = 1  # refused inside the category, accepted outside it
    channel, _ = run(T.open_ticket(guild, m))
    assert channel.category is None
    other = guild.member("other")
    guild.refuse_next = 2  # refused everywhere
    with pytest.raises(T.TicketError):
        run(T.open_ticket(guild, other))
    assert storage.data["ticket_count"] == 1  # the number was handed back
    assert all(t["user_id"] != other.id for t in storage.data["open_tickets"].values())


def test_forget_missing_tickets_waits_for_ready(guild):
    m = guild.member()
    channel, _ = run(T.open_ticket(guild, m))
    bot = types.SimpleNamespace(is_ready=lambda: False, get_channel=lambda i: None)
    assert T.forget_missing_tickets(bot) == 0 and storage.data["open_tickets"]
    bot = types.SimpleNamespace(is_ready=lambda: True, get_channel=guild.get_channel)
    assert T.forget_missing_tickets(bot) == 0
    guild.channels.remove(channel)
    assert T.forget_missing_tickets(bot) == 1 and not storage.data["open_tickets"]


# ---------------------------------------------------------------- creators

class Response:
    def __init__(self): self.done = False; self.sent = []; self.modal = None
    def is_done(self): return self.done
    async def send_message(self, text=None, **kw): self.done = True; self.sent.append((text, kw))
    async def defer(self, **kw): self.done = True
    async def send_modal(self, modal): self.done = True; self.modal = modal


class Interaction:
    def __init__(self, guild, user):
        self.guild, self.user = guild, user; self.response = Response(); self.followups = []
        self.followup = types.SimpleNamespace(send=self._follow)
        self.channel = types.SimpleNamespace(name="content-creators")
    async def _follow(self, text=None, **kw): self.followups.append((text, kw))
    @property
    def said(self): return " ".join(t or "" for t, _ in self.response.sent + self.followups)


def test_links():
    assert C.clean_link("youtube.com/@foxie") == "https://youtube.com/@foxie"
    assert C.clean_link("https://www.twitch.tv/foxie") == "https://www.twitch.tv/foxie"
    for bad in ("", "my channel", "foxie", "https://youtube.com", "https://youtube.com/", "http://", "x" * 400):
        assert C.clean_link(bad) is None, bad
    assert C.platform_of("https://www.twitch.tv/foxie") == "Twitch"
    assert C.platform_of("https://m.youtube.com/@foxie") == "YouTube"
    assert C.platform_of("https://notyoutube.com/@foxie") == "Other"


def test_several_links_in_one_box():
    links, bad = C.clean_links("youtube.com/@foxie\nhttps://twitch.tv/foxie, tiktok.com/@foxie ; <https://kick.com/foxie>")
    assert links == ["https://youtube.com/@foxie", "https://twitch.tv/foxie", "https://tiktok.com/@foxie",
                     "https://kick.com/foxie"] and bad == []
    # the same place twice counts once
    assert C.clean_links("twitch.tv/foxie https://twitch.tv/foxie/")[0] == ["https://twitch.tv/foxie"]
    links, bad = C.clean_links("twitch.tv/foxie and my youtube")
    assert links == ["https://twitch.tv/foxie"] and bad == ["and", "my", "youtube"]
    assert C.clean_links("   ") == ([], [])


def test_creator_with_several_places_gets_one_ticket_listing_all(guild):
    async def go():
        m = guild.member("multi")
        i = Interaction(guild, m)
        await C.submit_request(i, "youtube.com/@multi\ntwitch.tv/multi\nhttps://tiktok.com/@multi", "MULTI")
        (channel_id, ticket), = storage.data["open_tickets"].items()
        field = next(f for f in guild.get_channel(int(channel_id)).sent[0].embed.fields if f.name.startswith("Where"))
        assert field.name == "Where they post (3 places)"
        assert field.value.split("\n") == ["YouTube: https://youtube.com/@multi", "Twitch: https://twitch.tv/multi",
                                           "TikTok: https://tiktok.com/@multi"]
        assert [p["platform"] for p in ticket["links"]] == ["YouTube", "Twitch", "TikTok"]
        answer = storage.data["creators"]["answers"][str(m.id)]
        assert len(answer["links"]) == 3 and answer["link"] == "https://youtube.com/@multi"

        # one piece that is not a link refuses the lot and says which piece
        other = guild.member("other")
        i = Interaction(guild, other)
        await C.submit_request(i, "twitch.tv/other and youtube", "")
        assert "`and`" in i.said and "`youtube`" in i.said and len(storage.data["open_tickets"]) == 1
        # too many
        i = Interaction(guild, other)
        await C.submit_request(i, " ".join(f"twitch.tv/other{n}" for n in range(7)), "")
        assert "the most I can take is 6" in i.said and len(storage.data["open_tickets"]) == 1
        # very long links still fit in the ticket message
        i = Interaction(guild, other)
        await C.submit_request(i, "\n".join("youtube.com/@" + "x" * 250 + str(n) for n in range(6)), "")
        channel = guild.get_channel(int(list(storage.data["open_tickets"])[-1]))
        field = next(f for f in channel.sent[0].embed.fields if f.name.startswith("Where"))
        assert len(field.value) <= 1024 and "more" in field.value
        assert len(storage.data["open_tickets"][str(channel.id)]["links"]) == 6
    run(go())


def test_channel_is_for_verified_only(guild):
    channel = run(C.make_channel(guild))
    assert channel.name == "content-creators"
    assert channel.overwrites[guild.default_role].view_channel is False
    assert channel.overwrites[guild.verified].view_channel is True
    assert channel.overwrites[guild.verified].send_messages is False
    assert isinstance(channel.sent[0].view, C.CreatorPanelView)
    assert storage.data["creators"]["config"]["channel_id"] == channel.id


def test_not_a_creator_and_unverified(guild):
    async def go():
        view = C.CreatorPanelView()
        m = guild.member()
        i = Interaction(guild, m)
        await view.not_creator.callback(i)
        assert storage.data["creators"]["answers"][str(m.id)]["creator"] is False
        assert i.response.sent[0][1]["ephemeral"] is True
        stranger = guild.member("stranger", verified=False)
        i = Interaction(guild, stranger)
        await view.creator.callback(i)
        assert "verified first" in i.said and str(stranger.id) not in storage.data["creators"]["answers"]
    run(go())


def test_creator_wants_code_opens_a_ticket(guild):
    async def go():
        m = guild.member("foxie")
        storage.data["players"][str(m.id)] = {"steam_id": "76561198000000001", "steam_name": "Foxie",
                                             "cs_name": "FOXIE", "steam_link_verified": True}
        i = Interaction(guild, m)
        await C.CreatorPanelView().creator.callback(i)
        text, kw = i.response.sent[0]
        assert "creator code" in text and isinstance(kw["view"], C.CodeOfferView)
        assert storage.data["creators"]["answers"][str(m.id)]["creator"] is True

        i = Interaction(guild, m)
        await C.CodeOfferView().yes.callback(i)
        assert isinstance(i.response.modal, C.CreatorLinkModal)

        # a bad link opens nothing
        i = Interaction(guild, m)
        await C.submit_request(i, "my channel is foxie", "")
        assert "doesn't look like a link" in i.said and not storage.data["open_tickets"]
        # a bad code opens nothing
        i = Interaction(guild, m)
        await C.submit_request(i, "twitch.tv/foxie", "FO XIE!")
        assert "3 to 16 letters" in i.said and not storage.data["open_tickets"]

        i = Interaction(guild, m)
        await C.submit_request(i, "twitch.tv/foxie", "foxie")
        (channel_id, ticket), = storage.data["open_tickets"].items()
        channel = guild.get_channel(int(channel_id))
        assert channel.name == "creator-0001" and ticket["kind"] == "creator"
        assert ticket["link"] == "https://twitch.tv/foxie" and ticket["wanted_code"] == "FOXIE"
        first = channel.sent[0]
        assert guild.staff.mention in first.content and isinstance(first.view, T.TicketCloseView)
        body = " ".join(f"{f.name} {f.value}" for f in first.embed.fields)
        assert "Twitch: https://twitch.tv/foxie" in body and "FOXIE" in body
        assert "76561198000000001" in body and "proven through the launcher" in body
        assert channel.mention in i.said
        answer = storage.data["creators"]["answers"][str(m.id)]
        assert answer["wants_code"] is True and answer["ticket_number"] == 1

        # a second request while the first is open is refused, at both steps
        i = Interaction(guild, m)
        await C.CodeOfferView().yes.callback(i)
        assert i.response.modal is None and "already have a creator code request open" in i.said
        i = Interaction(guild, m)
        await C.submit_request(i, "twitch.tv/foxie", "")
        assert len(storage.data["open_tickets"]) == 1

        # a support ticket is still allowed alongside it
        support, _ = await T.open_ticket(guild, m)
        assert support.name == "ticket-0002"

        # closed, but asked again within a day: told to wait
        storage.data["open_tickets"].pop(channel_id)
        i = Interaction(guild, m)
        await C.submit_request(i, "twitch.tv/foxie", "")
        assert "another request" in i.said and len(storage.data["open_tickets"]) == 1
    run(go())


def test_no_steam_on_file_and_no_thanks(guild):
    async def go():
        m = guild.member("nosteam")
        i = Interaction(guild, m)
        await C.submit_request(i, "https://youtube.com/@nosteam", "")
        (channel_id, _), = storage.data["open_tickets"].items()
        body = " ".join(f"{f.name} {f.value}" for f in guild.get_channel(int(channel_id)).sent[0].embed.fields)
        assert "None on file" in body and "No preference" in body

        other = guild.member("other")
        i = Interaction(guild, other)
        await C.CodeOfferView().no.callback(i)
        assert storage.data["creators"]["answers"][str(other.id)]["wants_code"] is False
        assert len(storage.data["open_tickets"]) == 1
    run(go())


# ---------------------------------------------------------------- automod

class Message:
    def __init__(self, author, channel, content="hi"):
        self.author, self.channel, self.guild, self.content = author, channel, channel.guild, content
        self.mentions, self.role_mentions, self.deleted = [], [], False
    async def delete(self): self.deleted = True


def make_automod(guild):
    http = types.SimpleNamespace(deleted=[])
    async def delete_channel_permissions(channel_id, target, reason=None):
        http.deleted.append((channel_id, target))
        channel = guild.get_channel(channel_id)
        for key in list(channel.overwrites):
            if key.id == target: channel.overwrites.pop(key)
    http.delete_channel_permissions = delete_channel_permissions
    bot = types.SimpleNamespace(get_guild=lambda i: guild if i == guild.id else None, http=http, guilds=[guild])
    return A.AutoMod(bot), http


def spam(cog, member, channel, count=3):
    async def go():
        for _ in range(count):
            await cog.on_message(Message(member, channel))
    # isinstance(message.author, discord.Member) is checked by the cog
    original = A.discord.Member
    A.discord.Member = Member
    try:
        run(go())
    finally:
        A.discord.Member = original


def test_spam_mute_ends_after_30_minutes(guild):
    cog, _ = make_automod(guild)
    general = guild.mk("general")
    m = guild.member("spammer")
    spam(cog, m, general)
    assert general.overwrites[m].send_messages is False
    (record,) = storage.data["automod"]["spam_mutes"]
    assert 29 * 60 < record["until"] - time.time() <= 30 * 60
    assert "30 minutes" in general.sent[-1].content

    # not yet
    assert run(cog.lift_due_spam_mutes()) == 0
    assert general.overwrites[m].send_messages is False
    # 30 minutes later, and after a restart (a fresh cog reading data.json)
    record["until"] = time.time() - 1
    cog2, _ = make_automod(guild)
    assert run(cog2.lift_due_spam_mutes()) == 1
    assert m not in general.overwrites and storage.data["automod"]["spam_mutes"] == []


def test_spam_mute_in_a_ticket_keeps_their_other_rights(guild):
    cog, _ = make_automod(guild)
    m = guild.member("spammer")
    ticket, _ = run(T.open_ticket(guild, m))
    spam(cog, m, ticket)
    assert ticket.overwrites[m].send_messages is False and ticket.overwrites[m].view_channel is True
    storage.data["automod"]["spam_mutes"][0]["until"] = 0
    run(cog.lift_due_spam_mutes())
    assert ticket.overwrites[m].send_messages is True and ticket.overwrites[m].view_channel is True


def test_spam_mute_of_someone_who_left_and_one_staff_undid(guild):
    cog, http = make_automod(guild)
    general = guild.mk("general")
    left, undone = guild.member("left"), guild.member("undone")
    spam(cog, left, general); spam(cog, undone, general)
    guild.members.remove(left)
    general.overwrites.pop(undone)  # staff restored it by hand
    for record in storage.data["automod"]["spam_mutes"]:
        record["until"] = 0
    assert run(cog.lift_due_spam_mutes()) == 2
    assert http.deleted == [(general.id, left.id)] and not general.overwrites.get(left)
    assert storage.data["automod"]["spam_mutes"] == []


def test_spam_mute_that_cannot_be_lifted_gives_up_after_five_tries(guild):
    cog, _ = make_automod(guild)
    general = guild.mk("general")
    m = guild.member("spammer")
    spam(cog, m, general)
    storage.data["automod"]["spam_mutes"][0]["until"] = 0
    guild.forbid_permissions = True
    for attempt in range(A.LIFT_TRIES - 1):
        assert run(cog.lift_due_spam_mutes()) == 0
    assert run(cog.lift_due_spam_mutes()) == 1
    assert storage.data["automod"]["spam_mutes"] == []


def test_spam_in_a_thread_mutes_the_parent_channel(guild):
    cog, _ = make_automod(guild)
    general = guild.mk("general")
    thread = types.SimpleNamespace(guild=guild, parent=general, name="a thread", mention="#thread", id=next(_ids),
                                   send=general.send)
    m = guild.member("spammer")
    spam(cog, m, thread)
    assert general.overwrites[m].send_messages is False
