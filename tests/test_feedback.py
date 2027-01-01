"""2 Nov 2026. Stand-in server tests for the leave-feedback channel: reviews
going to the website, feedback going to the staff notifications channel, the
Hide / Show button, reviews kept and sent again when the website can't be
reached, and the review score channel under the live numbers."""
import os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord
import pytest

import storage
from cogs import feedback as FB, live_info as LI
from cogs import feedback_support_rating, feedback_website
from tests.test_live_league import Guild, Member, Chan, Bot, run


class Response:
    def __init__(self):
        self.sent = []; self.modal = None; self.deferred = False; self._done = False
    def is_done(self): return self._done
    async def send_message(self, content=None, **kw):
        self.sent.append((content, kw)); self._done = True
    async def defer(self, **kw):
        self.deferred = True; self._done = True
    async def send_modal(self, modal):
        self.modal = modal; self._done = True


class Followup:
    def __init__(self): self.sent = []
    async def send(self, content=None, **kw): self.sent.append((content, kw))


class Interaction:
    def __init__(self, guild, user, message=None):
        self.guild = guild; self.user = user; self.message = message
        self.response = Response(); self.followup = Followup()
        self.client = types.SimpleNamespace(get_cog=lambda name: None)
    def texts(self):
        return [c for c, _ in self.response.sent] + [c for c, _ in self.followup.sent]


@pytest.fixture
def world(monkeypatch):
    d = storage.data
    for key in ("feedback", "live_info"):
        d.pop(key, None)
    d["players"].clear()
    d["automod"]["banned_words"] = ["badword"]
    guild = Guild()
    d["verification"]["config"]["verified_role_id"] = guild.verified.id
    staff_role = discord.utils.get(guild.roles, name="Staff")
    if staff_role is None:
        staff_role = run(guild.create_role("Staff"))
    d["config"]["staff_role_id"] = staff_role.id
    run(guild.create_role("Owner")).id = storage.OWNER_ROLE_ID  # this is our own server
    player = Member(guild, "gary"); player.display_name = "Gary"; player.roles.append(guild.verified)
    mod = Member(guild, "mod"); mod.display_name = "Mod"; mod.roles.append(staff_role)
    calls = []
    answers = {"saveReview": {"id": 7, "created": True, "hidden": 0}, "setReviewHidden": None}

    async def fake_api(method, *args):
        calls.append((method, args))
        answer = answers.get(method)
        if isinstance(answer, Exception):
            raise answer
        if method == "setReviewHidden":
            return {"id": args[0], "hidden": 1 if args[1] else 0}
        return answer

    async def fake_summary():
        return {"average": 4.4, "count": 14}

    monkeypatch.setattr(FB, "call_api", fake_api)
    monkeypatch.setattr(feedback_support_rating, "call_api", fake_api)
    monkeypatch.setattr(FB, "fetch_summary", fake_summary)
    monkeypatch.setattr(feedback_website, "API_URL", "http://db-api")
    monkeypatch.setattr(feedback_website, "API_TOKEN", "token")
    cog = FB.Feedback(Bot(guild))
    cog.update_soon = lambda: None
    return types.SimpleNamespace(guild=guild, player=player, mod=mod, cog=cog, calls=calls, answers=answers)


def test_counter_name():
    assert FB.counter_name({"average": 4.36, "count": 14}) == "⭐ Reviews: 4.4 / 5 (14)"
    assert FB.counter_name({"average": None, "count": 0}) == "⭐ Reviews: none yet"
    assert FB.counter_name({"average": 9, "count": 3}) is None
    assert FB.counter_name(None) is None
    assert FB.counter_name({"error": "internal_error"}) is None


def test_waiting_and_review_number():
    stamps = {"5": 1000.0}
    assert FB.wait_left(stamps, 5, 600, now=1300) == 300
    assert FB.wait_left(stamps, 5, 600, now=1700) == 0
    assert FB.wait_left(stamps, 6, 600, now=1300) == 0
    message = types.SimpleNamespace(embeds=[discord.Embed(title="x").set_footer(text="Review number 42")])
    assert FB.review_id_from(message) == 42
    assert FB.review_id_from(types.SimpleNamespace(embeds=[])) is None


def test_setup_makes_the_channel_buttons_staff_channel_and_counter(world):
    g = world.guild
    run(LI.make_everything(g))
    done = run(world.cog.make_everything(g))
    names = [c.name for c in g.channels]
    assert "leave-feedback" in names and "staff-notifications" in names
    panel = discord.utils.get(g.channels, name="leave-feedback")
    assert panel.messages and isinstance(panel.messages[0].kw["view"], FB.PanelView)
    # nobody can type in the panel channel; only verified players can see it
    assert panel.overwrites[g.default_role].view_channel is False
    staff = discord.utils.get(g.channels, name="staff-notifications")
    assert staff.overwrites[g.default_role].view_channel is False
    # the score channel sits in the live numbers category and nobody can join it
    counter = g.get_channel(FB.conf()["counter_id"])
    assert counter.kind == "voice" and counter.category is g.get_channel(LI.conf()["category_id"])
    assert counter.overwrites[g.default_role].connect is False
    assert counter.name == "⭐ Reviews: 4.4 / 5 (14)"
    assert len(done) == 4
    # running it again changes nothing
    assert run(world.cog.make_everything(g)) == []


def test_the_channel_goes_below_updates_in_the_information_section(world, monkeypatch):
    g = world.guild
    moves = []

    async def move(self, **kw):
        moves.append((self.name, kw))
        self.category = kw.get("category")
    monkeypatch.setattr(Chan, "move", move, raising=False)
    info = run(g.create_category("📋 Information"))
    updates = run(g.create_text_channel("📢┃updates", category=info))
    run(world.cog.make_everything(g))
    panel = discord.utils.get(g.channels, name="leave-feedback")
    assert panel.category is info
    name, kw = moves[-1]
    assert name == "leave-feedback" and kw["after"] is updates and kw["sync_permissions"] is False
    # its own permissions are kept: still verified-only
    assert panel.overwrites[g.default_role].view_channel is False
    # done once: if staff drag it elsewhere, it stays there
    run(world.cog.make_everything(g))
    assert len(moves) == 1


def test_our_staff_notifications_channel_is_used_first(world):
    g = world.guild
    named = run(g.create_text_channel("staff-notifications-old"))
    ours = run(g.create_text_channel("staff-alerts"))
    ours.id = FB.DEFAULT_STAFF_CHANNEL_ID
    assert FB.find_staff_channel(g) is ours
    assert named is not ours


def test_an_existing_staff_notifications_channel_is_used(world):
    g = world.guild
    existing = run(g.create_text_channel("\U0001F4E2┃staff-notifications"))
    assert FB.find_staff_channel(g) is existing
    run(world.cog.make_everything(g))
    assert len([c for c in g.channels if "staff" in c.name]) == 1


def test_unverified_players_cannot_review_or_send_feedback(world):
    stranger = Member(world.guild, "stranger")
    for start in (world.cog.start_review, world.cog.start_feedback):
        i = Interaction(world.guild, stranger)
        run(start(i))
        assert "verified first" in i.texts()[0]


def test_a_review_goes_to_the_website_and_the_staff_channel(world):
    g = world.guild
    run(world.cog.make_everything(g))
    storage.data["players"][str(world.player.id)] = {
        "steam_id": "76561198000000001", "cs_name": "GaryCS", "steam_link_verified": True}
    i = Interaction(g, world.player)
    run(world.cog.start_review(i))
    select = i.response.sent[0][1]["view"].children[0]
    assert [o.value for o in select.options] == ["5", "4", "3", "2", "1"]
    # picking stars opens the form, with their CS:GO Project name filled in
    pick = Interaction(g, world.player)
    select._values = ["4"]
    run(select.callback(pick))
    modal = pick.response.modal
    assert isinstance(modal, FB.ReviewModal) and modal.stars == 4
    assert modal.shown_name.default == "GaryCS"
    form = Interaction(g, world.player)
    run(world.cog.submit_review(form, 4, "  Gary   CS ", "Good servers, @everyone should play"))
    method, args = world.calls[-1]
    assert method == "saveReview"
    review = args[0]
    assert review == {"discordId": str(world.player.id), "steamId": "76561198000000001", "stars": 4,
                      "name": "Gary CS", "text": "Good servers, @everyone should play", "held": False}
    assert "on the website now" in form.texts()[-1]
    staff = FB.find_staff_channel(g)
    posted = staff.messages[-1]
    embed = posted.kw["embed"]
    assert embed.footer.text == "Review number 7"
    assert "@everyone" not in embed.description  # no pings from a review
    assert posted.kw["allowed_mentions"].everyone is False
    assert isinstance(posted.kw["view"], FB.ReviewStaffView)
    # a second review straight away has to wait
    again = Interaction(g, world.player)
    run(world.cog.start_review(again))
    assert "change it again in 10 minutes" in again.texts()[0]


def test_a_review_with_a_banned_word_is_held_back(world):
    g = world.guild
    run(world.cog.make_everything(g))
    world.answers["saveReview"] = {"id": 8, "created": True, "hidden": 2}
    form = Interaction(g, world.player)
    run(world.cog.submit_review(form, 1, "Gary", "this is a BADWORD game"))
    assert world.calls[-1][1][0]["held"] is True
    assert "Staff will have a look" in form.texts()[-1]
    embed = FB.find_staff_channel(g).messages[-1].kw["embed"]
    assert any("Held back" in f.value for f in embed.fields)


def test_reviews_are_kept_and_sent_again_when_the_website_is_down(world):
    g = world.guild
    run(world.cog.make_everything(g))
    world.answers["saveReview"] = FB.ApiError("could not reach the database API")
    form = Interaction(g, world.player)
    run(world.cog.submit_review(form, 5, "Gary", "first"))
    run(world.cog.submit_review(Interaction(g, world.player), 5, "Gary", "second"))
    pending = FB.conf()["pending_reviews"]
    assert len(pending) == 1 and pending[0]["text"] == "second"  # only the newest from each person
    assert "within a few minutes" in form.texts()[-1]
    staff = FB.find_staff_channel(g)
    before = len(staff.messages)
    assert run(world.cog.send_pending()) == 0  # still down
    world.answers["saveReview"] = {"id": 9, "created": True, "hidden": 0}
    assert run(world.cog.send_pending()) == 1
    assert FB.conf()["pending_reviews"] == []
    assert len(staff.messages) == before + 1


def test_feedback_goes_to_the_staff_channel(world):
    g = world.guild
    run(world.cog.make_everything(g))
    i = Interaction(g, world.player)
    run(world.cog.start_feedback(i))
    select = i.response.sent[0][1]["view"].children[0]
    assert [o.value for o in select.options] == ["bug", "improvement", "like", "wish"]
    pick = Interaction(g, world.player)
    select._values = ["bug"]
    run(select.callback(pick))
    assert isinstance(pick.response.modal, FB.FeedbackModal) and pick.response.modal.where is not None
    form = Interaction(g, world.player)
    run(world.cog.submit_feedback(form, "bug", "The launcher froze on accept <@&123456789012345678>", "Mirage, last night"))
    posted = FB.find_staff_channel(g).messages[-1]
    embed = posted.kw["embed"]
    assert "Bug report" in embed.title and "<@&123456789012345678>" not in embed.description
    assert posted.kw["allowed_mentions"].roles is False
    assert any(f.name == "Where and when" for f in embed.fields)
    assert "Thanks for reporting it" in form.texts()[-1]
    # only staff see it: nothing was posted in the public panel channel
    panel = discord.utils.get(g.channels, name="leave-feedback")
    assert len(panel.messages) == 1
    # a second one straight away has to wait
    again = Interaction(g, world.player)
    run(world.cog.start_feedback(again))
    assert "send more in 2 minutes" in again.texts()[0]
    # improvement, like and wish have no "where" box
    for kind in ("improvement", "like", "wish"):
        assert FB.FeedbackModal(world.cog, kind).where is None
    # Discord refuses a form whose titles or labels are too long
    for kind, *_ in FB.FEEDBACK_KINDS:
        modal = FB.FeedbackModal(world.cog, kind)
        assert len(modal.title) <= 45
        assert all(len(item.label) <= 45 and len(item.placeholder or "") <= 100 for item in modal.children)
    for stars in range(1, 6):
        modal = FB.ReviewModal(world.cog, stars, world.player)
        assert len(modal.title) <= 45 and all(len(item.label) <= 45 for item in modal.children)


def test_staff_can_hide_and_show_a_review(world):
    g = world.guild
    run(world.cog.make_everything(g))
    run(world.cog.submit_review(Interaction(g, world.player), 5, "Gary", "great"))
    posted = FB.find_staff_channel(g).messages[-1]
    edits = []

    async def edit(**kw): edits.append(kw)
    message = types.SimpleNamespace(embeds=[posted.kw["embed"]], edit=edit)
    # a player can't press it
    i = Interaction(g, world.player, message)
    run(world.cog.toggle_review(i))
    assert "Only staff" in i.texts()[0]
    assert not any(m == "setReviewHidden" for m, _ in world.calls)
    # staff hide it, then show it again
    i = Interaction(g, world.mod, message)
    run(world.cog.toggle_review(i))
    assert world.calls[-1] == ("setReviewHidden", (7, True))
    assert FB.conf()["review_state"]["7"] == 1
    assert edits[-1]["view"].children[0].label == "Show on website"
    assert "hidden" in i.texts()[-1]
    i = Interaction(g, world.mod, message)
    run(world.cog.toggle_review(i))
    assert world.calls[-1] == ("setReviewHidden", (7, False))
    assert edits[-1]["view"].children[0].label == "Hide from website"
    # the button keeps the same id whichever way round, so it works after a restart
    assert FB.ReviewStaffView(hidden=True).children[0].custom_id == FB.ReviewStaffView().children[0].custom_id


def test_the_counter_only_renames_when_the_score_changes(world, monkeypatch):
    g = world.guild
    run(world.cog.make_everything(g))
    counter = g.get_channel(FB.conf()["counter_id"])
    renames = counter.renames
    assert run(world.cog.update_counter(g)) is False
    assert counter.renames == renames

    async def changed(): return {"average": 4.5, "count": 15}
    monkeypatch.setattr(FB, "fetch_summary", changed)
    assert run(world.cog.update_counter(g)) is True
    assert counter.name == "⭐ Reviews: 4.5 / 5 (15)"

    async def broken(): return None
    monkeypatch.setattr(FB, "fetch_summary", broken)
    assert run(world.cog.update_counter(g)) is False
    assert counter.name == "⭐ Reviews: 4.5 / 5 (15)"  # a failed read never blanks it


# 17 Dec 2026: the support ticket rating goes on the website too.

@pytest.fixture
def ratings_back():
    """Puts data.json's ticket ratings back afterwards, for the ticket tests."""
    before = storage.data.get("ticket_ratings")
    yield
    if before is None:
        storage.data.pop("ticket_ratings", None)
    else:
        storage.data["ticket_ratings"] = before


def test_the_support_rating_is_sent_once_and_again_when_it_changes(world, ratings_back):
    d = storage.data
    d["ticket_ratings"] = {"count": 0, "total": 0, "by_star": {}, "pending": {}}
    assert run(FB.send_support_rating()) is False  # nothing to send before the first rating
    assert not [c for c in world.calls if c[0] == "saveSupportRating"]

    d["ticket_ratings"].update(count=3, total=14, by_star={"4": 1, "5": 2})
    assert run(FB.send_support_rating()) is True
    sent = [args for method, args in world.calls if method == "saveSupportRating"]
    assert sent == [({"count": 3, "sum": 14, "breakdown": {"1": 0, "2": 0, "3": 0, "4": 1, "5": 2}},)]
    # Only totals: nothing that names a player or a ticket.
    assert set(sent[0][0]) == {"count", "sum", "breakdown"}

    assert run(FB.send_support_rating()) is False  # unchanged, not sent again
    d["ticket_ratings"].update(count=4, total=15, by_star={"1": 1, "4": 1, "5": 2})
    assert run(FB.send_support_rating()) is True
    assert len([c for c in world.calls if c[0] == "saveSupportRating"]) == 2


def test_the_support_rating_is_tried_again_when_the_website_is_down(world, ratings_back):
    d = storage.data
    d["ticket_ratings"] = {"count": 2, "total": 9, "by_star": {"4": 1, "5": 1}, "pending": {}}
    world.answers["saveSupportRating"] = FB.ApiError("the database API on the VPS is older than the bot")
    assert run(FB.send_support_rating()) is False
    assert FB.conf()["support_sent"] is None
    world.answers["saveSupportRating"] = {"count": 2, "average": 4.5}
    run(world.cog.retry.coro(world.cog))  # the five minute loop
    assert FB.conf()["support_sent"] is not None


def test_broken_rating_numbers_are_not_sent(world, ratings_back):
    d = storage.data
    for broken in ({"count": "lots", "total": 5}, {"count": 2, "total": 11}, {"count": 2, "total": 1}, "nope"):
        d["ticket_ratings"] = broken
        assert FB.support_totals() is None
        assert run(FB.send_support_rating()) is False


def test_feedback_command_says_what_the_website_shows_for_support(world, ratings_back):
    storage.data["ticket_ratings"] = {"count": 0, "total": 0, "by_star": {}, "pending": {}}
    assert "nothing yet" in FB.support_status_line({"average": 4.4, "count": 14})
    storage.data["ticket_ratings"].update(count=27, total=124)
    assert "isn't showing it yet" in FB.support_status_line({"average": 4.4, "count": 14})
    line = FB.support_status_line({"average": 4.4, "count": 14, "support": {"average": 4.6, "count": 27}})
    assert "4.6 out of 5 from 27 ticket ratings" in line
