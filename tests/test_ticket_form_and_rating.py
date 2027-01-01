"""21 Nov 2026. Stand-in server tests for:
  - the ticket form: a ticket only opens once the player has described the
    problem, and the ticket then asks for the right files for that problem
  - the old react-to-open panel being given its buttons
  - closing: reason and star rating, no confirm step; staff closing asks the
    player for the stars by DM; the average shows on the panel
"""
import os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import discord
import pytest

import storage
from cogs import tickets as T, ticket_close, ticket_forms, ticket_open, ticket_rating, ticket_rating_dm, ticket_topics
import test_creators_tickets_automod as F
from test_creators_tickets_automod import guild, run  # noqa: F401 - guild is a fixture


class Response(F.Response):
    def __init__(self):
        super().__init__(); self.edited = None
    async def edit_message(self, **kw): self.done = True; self.edited = kw


class Interaction(F.Interaction):
    def __init__(self, guild, user, channel=None, message=None):
        super().__init__(guild, user)
        self.response = Response()
        self.channel = channel or types.SimpleNamespace(id=1, name="support")
        self.message = message


class PanelMessage:
    def __init__(self, mid, title="Support Tickets", text="Please react with the emoji below and a staff member will be with you ASAP."):
        self.id = mid; self.embeds = [discord.Embed(title=title, description=text)]
        self.view = None; self.reactions_cleared = False; self.edits = 0
    async def edit(self, embed=None, view=discord.utils.MISSING, **kw):
        self.edits += 1
        if embed is not None: self.embeds = [embed]
        if view is not discord.utils.MISSING: self.view = view
    async def clear_reactions(self): self.reactions_cleared = True


def with_messages(channel, *messages):
    held = {m.id: m for m in messages}
    async def fetch_message(mid):
        if mid not in held:
            raise discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
        return held[mid]
    channel.fetch_message = fetch_message
    return channel


@pytest.fixture(autouse=True)
def clean():
    d = storage.data
    d.pop("ticket_ratings", None)
    for key in ("panel_message_id", "panel_channel_id", "panel_style", "panel_title", "panel_description"):
        d["config"].pop(key, None)
    ticket_close._closing.clear(); ticket_open._opening.clear()
    ticket_close.CLOSE_DELAY_SECONDS = 0
    yield


GOOD = "The launcher stays on a black screen after I sign in"


def open_with_form(guild, member, topic="launcher", **answers):
    answers = {"summary": GOOD, "when": "since the update last night", **answers}
    i = Interaction(guild, member)
    run(ticket_forms.submit_ticket_form(i, topic, answers))
    return i


# ---------------------------------------------------------------- the form

def test_every_kind_of_problem_fits_discords_limits():
    assert list(ticket_topics.TOPICS) == ["launcher", "game", "install", "report", "ban", "payment", "other"]
    for key, topic in ticket_topics.TOPICS.items():
        questions = topic["questions"]
        assert 1 <= len(questions) <= 5, key
        assert questions[0]["id"] == "summary" and questions[0]["required"] and questions[0]["min"] >= 20, key
        assert len({q["id"] for q in questions}) == len(questions), key
        assert len(topic["button"]) <= 45, key          # also the form's title
        for q in questions:
            assert len(q["label"]) <= 45, q["label"]
            assert len(q.get("placeholder") or "") <= 100, q["placeholder"]
        assert len(topic["evidence"]) <= 4000, key
        modal = ticket_forms.TicketFormModal(key)
        assert [c.custom_id for c in modal.children] == [q["id"] for q in questions]
    view = T.TicketPanelView()
    assert [b.custom_id for b in view.children] == [f"csticket:open:{k}" for k in ticket_topics.TOPICS]
    for row in range(5):
        assert sum(1 for b in view.children if b.row == row) <= 5
    assert view.is_persistent() and T.RateSupportView().is_persistent()


def test_descriptions_that_say_nothing_are_refused():
    for bad in ("", "help", "help me please", "aaaaaaaaaaaaaaaaaaaaaaaaaa", "a a a a a a a a a a a a a a a a a a a a a a",
                "launcherbrokenpleasehelpme"):
        assert ticket_forms.too_thin(bad), bad
    for good in (GOOD, "game crashes when joining a match", "cant open cases, button does nothing"):
        assert not ticket_forms.too_thin(good), good


def test_pressing_a_button_shows_the_form_and_no_ticket_opens_yet(guild):
    m = guild.member("foxie")
    i = Interaction(guild, m)
    run(ticket_forms.start_ticket_form(i, "game"))
    assert isinstance(i.response.modal, ticket_forms.TicketFormModal) and i.response.modal.topic_key == "game"
    assert not storage.data["open_tickets"] and len(guild.channels) == 1


def test_the_form_opens_a_ticket_with_what_they_wrote_and_asks_for_the_log(guild):
    m = guild.member("foxie")
    storage.data["players"][str(m.id)] = {"steam_id": "76561198000000001", "steam_link_verified": True, "cs_name": "Foxie"}
    i = open_with_form(guild, m, error_message="Could not reach the server")
    (channel_id, ticket), = storage.data["open_tickets"].items()
    channel = guild.get_channel(int(channel_id))
    assert channel.name == "launcher-0001" and channel.mention in i.said
    assert ticket["kind"] == "support" and ticket["topic"] == "launcher" and ticket["summary"] == GOOD
    first, wanted = channel.sent
    assert first.embed.title == "Ticket #0001: Launcher problem" and isinstance(first.view, T.TicketCloseView)
    assert m.mention in first.content and guild.staff.mention in first.content
    fields = {f.name: f.value for f in first.embed.fields}
    assert fields["Kind of problem"] == "Launcher problem" and fields["The problem"] == GOOD
    assert fields["When did it start? What were you doing?"] == "since the update last night"
    assert fields["Any error message? (word for word)"] == "Could not reach the server"
    assert "76561198000000001" in fields["Steam account on file"] and "proven" in fields["Steam account on file"]
    assert wanted.embed.title == "What to send us now"
    text = wanted.embed.description
    assert "CSGO Project Launcher log" in text and "`logs` folder" in text
    assert "C:\\Program Files (x86)\\CSGO Project" in text


def test_each_kind_asks_for_its_own_evidence(guild):
    asks = {
        "game": ["gc_log.txt", "gc_log.1.txt", "game crashes", "GAME CRASH", ".dmp", "CSGO Project.exe"],
        "install": ["Send to the team", "CS-7K4QX"],
        "report": ["clip", "Steam profile link"],
        "ban": ["screenshot"],
        "payment": ["Patreon", "Link Patreon", "Never post card numbers"],
        "other": ["screenshots"],
    }
    for number, (topic, words) in enumerate(asks.items(), start=1):
        m = guild.member(topic)
        open_with_form(guild, m, topic=topic)
        channel = next(c for c in guild.channels if c.name.endswith(f"-{number:04d}"))
        assert channel.name.split("-")[0] == ticket_topics.TOPICS[topic]["prefix"]
        for word in words:
            assert word in channel.sent[1].embed.description, (topic, word)


def test_a_thin_description_opens_nothing_and_says_why(guild):
    m = guild.member("lazy")
    i = Interaction(guild, m)
    run(ticket_forms.submit_ticket_form(i, "game", {"summary": "game broke", "when": "now"}))
    assert not storage.data["open_tickets"] and len(guild.channels) == 1
    assert "too short" in i.said and "game broke" in i.said
    assert storage.data["ticket_count"] == 0


def test_one_support_ticket_at_a_time(guild):
    m = guild.member("twice")
    open_with_form(guild, m)
    (channel_id, _), = storage.data["open_tickets"].items()
    i = Interaction(guild, m)
    run(ticket_forms.start_ticket_form(i, "game"))
    assert i.response.modal is None and f"<#{channel_id}>" in i.said
    # a form that was already on screen when the first ticket opened
    i = open_with_form(guild, m, topic="game")
    assert len(storage.data["open_tickets"]) == 1 and "already have an open ticket" in i.said


def test_the_ticket_log_says_what_the_problem_is(guild):
    log = guild.mk("ticket-log")
    storage.data["config"]["ticket_log_channel_id"] = log.id
    open_with_form(guild, guild.member("logged"))
    fields = {f.name: f.value for f in log.sent[0].embed.fields}
    assert fields["Kind of problem"] == "Launcher problem" and fields["The problem"] == GOOD


# ---------------------------------------------------------------- the panel

def test_the_old_reaction_panel_gets_buttons_once(guild):
    general = with_messages(guild.mk("general"))
    support = with_messages(guild.mk("support"), panel := PanelMessage(777))
    guild.text_channels = [general, support]
    storage.data["config"]["panel_message_id"] = 777
    assert run(T.upgrade_old_panel(guild)) is True
    assert isinstance(panel.view, T.TicketPanelView) and panel.reactions_cleared
    assert panel.embeds[0].title == "Support Tickets" and panel.embeds[0].description == T.PANEL_TEXT
    config = storage.data["config"]
    assert config["panel_style"] == "buttons" and config["panel_channel_id"] == support.id
    assert run(T.upgrade_old_panel(guild)) is False and panel.edits == 1


def test_an_owners_own_panel_words_are_kept(guild):
    support = with_messages(guild.mk("support"), panel := PanelMessage(778, "Help desk", "Staff are around 6pm to midnight UK time."))
    guild.text_channels = [support]
    storage.data["config"]["panel_message_id"] = 778
    assert run(T.upgrade_old_panel(guild))
    assert panel.embeds[0].title == "Help desk"
    assert panel.embeds[0].description == "Staff are around 6pm to midnight UK time.\n\n" + T.PANEL_TEXT


def test_a_panel_that_cannot_be_found_is_left_for_next_time(guild):
    guild.text_channels = [with_messages(guild.mk("general"))]
    storage.data["config"]["panel_message_id"] = 779
    assert run(T.upgrade_old_panel(guild)) is False
    assert storage.data["config"].get("panel_style") != "buttons"


def test_a_reaction_no_longer_opens_a_ticket(guild):
    async def go():
        support = with_messages(guild.mk("support"), panel := PanelMessage(780))
        storage.data["config"]["panel_message_id"] = 780
        m = guild.member("reactor")
        bot = types.SimpleNamespace(get_guild=lambda i: guild)
        cog = T.Tickets(bot)
        payload = types.SimpleNamespace(member=m, message_id=780, emoji="🎫", guild_id=guild.id, channel_id=support.id)
        await T.Tickets.on_raw_reaction_add(cog, payload)
        assert not storage.data["open_tickets"]
        assert isinstance(panel.view, T.TicketPanelView)          # given its buttons there and then
        assert "buttons" in m.dms[0]
    run(go())


def test_cs_setup_posts_the_panel_with_buttons(guild):
    async def go():
        support = guild.mk("support")
        cog = T.Tickets(types.SimpleNamespace())
        i = Interaction(guild, guild.member("owner"))
        await cog.setup.callback(cog, i, support, guild.tickets, guild.staff)
        assert isinstance(support.sent[0].view, T.TicketPanelView)
        assert support.sent[0].embed.description == T.PANEL_TEXT
        config = storage.data["config"]
        assert config["panel_style"] == "buttons" and config["panel_channel_id"] == support.id
        assert config["staff_role_id"] == guild.staff.id and config["category_id"] == guild.tickets.id
    run(go())


# ---------------------------------------------------------------- closing

def test_star_ratings_are_read_kindly():
    reads = {"5": 5, " 4 ": 4, "5/5": 5, "4 stars": 4, "3 out of 5": 3, "five": 5, "Four stars": 4, "⭐⭐⭐": 3,
             "★★★★★": 5, "1": 1, "4.5": 4}
    for typed, stars in reads.items():
        assert ticket_rating.parse_stars(typed) == stars, typed
    for bad in ("", "0", "6", "10", "great", "⭐⭐⭐⭐⭐⭐", None, "-"):
        assert ticket_rating.parse_stars(bad) is None, bad


def ticket_of(guild, member):
    open_with_form(guild, member)
    channel_id = next(cid for cid, t in storage.data["open_tickets"].items() if t["user_id"] == member.id)
    return guild.get_channel(int(channel_id))


def test_the_player_closes_with_a_reason_and_stars_and_no_confirm(guild):
    m = guild.member("happy")
    channel = ticket_of(guild, m)
    i = Interaction(guild, m, channel)
    run(T.ask_to_close(i))
    modal = i.response.modal
    assert isinstance(modal, ticket_close.CloseTicketModal) and [c.custom_id for c in modal.children] == ["stars", "reason"]
    assert all(c.required for c in modal.children) and all(len(c.label) <= 45 for c in modal.children)

    # stars that cannot be read: the ticket stays open
    i = Interaction(guild, m, channel)
    run(ticket_close.close_ticket_now(i, "all fixed thanks", "brilliant", True))
    assert str(channel.id) in storage.data["open_tickets"] and not channel.deleted
    assert "1 to 5" in i.said and "all fixed thanks" in i.said

    i = Interaction(guild, m, channel)
    run(ticket_close.close_ticket_now(i, "all fixed thanks", "5", True))
    assert not storage.data["open_tickets"] and channel.deleted          # closed in one step
    assert "Ticket closed by" in i.said
    section = storage.data["ticket_ratings"]
    assert section["count"] == 1 and section["total"] == 5 and section["by_star"] == {"5": 1}
    assert ticket_rating.rating_line() == "★★★★★ 5.0 out of 5 from 1 rating"
    assert not m.dms                                                      # no DM: they already rated


def test_staff_close_with_a_reason_only_and_the_player_is_asked_by_dm(guild):
    async def go():
        m = guild.member("player")
        asked = []
        async def send(text=None, **kw):
            asked.append((text, kw)); return types.SimpleNamespace(id=4242)
        m.send = send
        staff = guild.member("mod")
        open_with_form_async = ticket_forms.submit_ticket_form(Interaction(guild, m), "launcher", {"summary": GOOD, "when": "today at 8pm"})
        await open_with_form_async
        (channel_id, _), = storage.data["open_tickets"].items()
        channel = guild.get_channel(int(channel_id))

        i = Interaction(guild, staff, channel)
        await T.ask_to_close(i)
        assert [c.custom_id for c in i.response.modal.children] == ["reason"]

        i = Interaction(guild, staff, channel)
        await ticket_close.close_ticket_now(i, "no reply from the player", None, False)
        assert not storage.data["open_tickets"] and channel.deleted
        assert storage.data["ticket_ratings"]["count"] == 0               # staff do not rate themselves
        (text, kw), = asked
        assert "#0001" in text and "no reply from the player" in text and isinstance(kw["view"], T.RateSupportView)
        assert storage.data["ticket_ratings"]["pending"]["4242"]["user_id"] == m.id

        ticket_rating_dm._bot = types.SimpleNamespace(get_guild=lambda i: guild)
        press = Interaction(guild, m, message=types.SimpleNamespace(id=4242))
        await ticket_rating_dm.rate_from_dm(press, 4)
        assert storage.data["ticket_ratings"]["count"] == 1 and storage.data["ticket_ratings"]["total"] == 4
        assert "4 out of 5" in press.response.edited["content"] and press.response.edited["view"] is None
        again = Interaction(guild, m, message=types.SimpleNamespace(id=4242))
        await ticket_rating_dm.rate_from_dm(again, 1)
        assert storage.data["ticket_ratings"]["count"] == 1 and "already counted" in again.said
    run(go())


def test_closed_dms_do_not_stop_a_staff_close(guild):
    async def go():
        m = guild.member("closed-dms")
        async def send(text=None, **kw):
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "Cannot send messages to this user")
        await ticket_forms.submit_ticket_form(Interaction(guild, m), "other", {"summary": GOOD})
        m.send = send
        (channel_id, _), = storage.data["open_tickets"].items()
        channel = guild.get_channel(int(channel_id))
        await ticket_close.close_ticket_now(Interaction(guild, guild.member("mod"), channel), "sorted in voice chat", None, False)
        assert channel.deleted and not storage.data["ticket_ratings"]["pending"]
    run(go())


def test_two_closes_at_once_only_close_it_once(guild):
    m = guild.member("double")
    channel = ticket_of(guild, m)
    ticket_close._closing.add(channel.id)
    i = Interaction(guild, m, channel)
    run(ticket_close.close_ticket_now(i, "fixed now thanks", "5", True))
    assert "already being closed" in i.said and storage.data["ticket_ratings"]["count"] == 0


def test_the_rating_shows_on_the_panel_the_next_ticket_and_the_transcript(guild):
    async def go():
        support = with_messages(guild.mk("support"), panel := PanelMessage(781))
        guild.text_channels = [support]
        storage.data["config"]["panel_message_id"] = 781
        await T.upgrade_old_panel(guild)
        assert not panel.embeds[0].fields                                 # nothing to show before the first rating

        log = guild.mk("ticket-log")
        storage.data["config"]["ticket_log_channel_id"] = log.id
        for stars, name in ((5, "one"), (4, "two")):
            m = guild.member(name)
            await ticket_forms.submit_ticket_form(Interaction(guild, m), "game", {"summary": GOOD, "when": "joining a match"})
            channel = next(c for c in guild.channels if c.name.startswith("game-") and not c.deleted)
            async def history(limit=None, oldest_first=True):
                yield types.SimpleNamespace(created_at=discord.utils.utcnow(), content="here is my gc_log", author=m)
            channel.history = history
            await ticket_close.close_ticket_now(Interaction(guild, m, channel), "sorted, thank you", str(stars), True)

        field, = panel.embeds[0].fields
        assert field.name == "How players rate our support"
        assert field.value == "★★★★★ 4.5 out of 5 from 2 ratings"

        headers = [s.embed for s in log.sent if s.embed.title.startswith("Ticket Transcript")]
        fields = {f.name: f.value for f in headers[-1].fields}
        assert fields["Support rating"] == "★★★★☆ 4 out of 5" and fields["Kind of problem"] == "Game problem or crash"
        assert fields["The problem"] == GOOD and fields["Reason"] == "sorted, thank you"
        closed = [s.embed for s in log.sent if s.embed.title == "Ticket Closed"]
        assert len(closed) == 2

        m = guild.member("three")
        await ticket_forms.submit_ticket_form(Interaction(guild, m), "other", {"summary": GOOD})
        channel = next(c for c in guild.channels if c.name == "ticket-0003")
        assert "4.5 out of 5 from 2 ratings" in channel.sent[0].embed.footer.text
    run(go())


def test_old_dm_asks_are_forgotten():
    import time
    section = ticket_rating.ratings()
    section["pending"]["1"] = {"asked_at": time.time() - 15 * 86400}
    section["pending"]["2"] = {"asked_at": time.time() - 60}
    ticket_rating_dm._forget_old_pending()
    assert list(section["pending"]) == ["2"]
