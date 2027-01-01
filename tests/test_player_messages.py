"""22 Dec 2026: tickets and staff replies for players with no Discord
(cogs/player_messages.py), with the stand-in server from the appeal tests."""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import discord  # noqa: E402

import host_api  # noqa: E402
import storage  # noqa: E402
from cogs import player_messages as P  # noqa: E402
from cogs import feedback, tickets, ticket_categories  # noqa: E402
from test_ban_appeals import FakeChannel, FakeGuild, FakeMember, STAFF_ROLE_ID  # noqa: E402

STEAM = "76561198000000601"


class FakeApi:
    def __init__(self):
        self.calls = []
        self.tickets = [{"id": 5, "steamId": STEAM, "topic": "Bug or crash", "text": "It closes on load.", "createdAt": 1}]
        self.posts = []
        self.unread = [{"steamId": STEAM, "unread": 2}]
        self.down = False

    async def __call__(self, method, *args):
        self.calls.append((method, args))
        if self.down:
            raise P.ApiError("could not reach the database API")
        if method == "listPlayerMessages":
            return {"tickets": list(self.tickets), "posts": list(self.posts)}
        if method == "markPlayerTicketOpen":
            self.tickets = [t for t in self.tickets if t["id"] != args[0]]
            return {"updated": True}
        if method == "markPlayerMessagesRelayed":
            self.posts = [p for p in self.posts if p["id"] not in args[0]]
            return {"updated": len(args[0])}
        if method == "playerUnread":
            return self.unread
        if method == "staffReplyToPlayer":
            return {"ok": True, "steamId": STEAM}
        if method == "closePlayerThread":
            return {"updated": True, "steamId": STEAM}
        raise AssertionError(method)


def _refused(why):
    return discord.HTTPException(types.SimpleNamespace(status=400, reason="Bad Request"), why)


async def strict_send(self, content=None, embed=None, view=None, allowed_mentions=None, file=None, nonce=None):
    """Round 3: the stand-in keeps Discord's real limits, so a message that is too long fails here too."""
    if content is not None and len(content) > 2000:
        raise _refused("content longer than 2000")
    if embed is not None:
        total = len(embed.title or "") + len(embed.description or "")
        if len(embed.title or "") > 256 or len(embed.description or "") > 4096:
            raise _refused("embed title or description too long")
        for field in embed.fields:
            if len(field.name) > 256 or len(field.value) > 1024:
                raise _refused("embed field too long")
            total += len(field.name) + len(field.value)
        if total > 6000:
            raise _refused("embed over 6000")
    if content is None and embed is None and file is None:
        raise _refused("empty message")
    if getattr(self, "refuse_all", False):
        raise _refused("refused")
    # Discord's enforce_nonce: a nonce it already took from this sender gives the old message back.
    seen = self.__dict__.setdefault("nonces", {})
    if nonce is not None and nonce in seen:
        return seen[nonce]
    self.sent.append({"content": content, "embed": embed, "view": view, "file": file, "nonce": nonce})
    message = types.SimpleNamespace(id=len(self.sent))
    if nonce is not None:
        seen[nonce] = message
    return message


def fake_history(self, limit=100, after=None):
    """What Discord shows in the channel: every message the stand-in took."""
    async def walk():
        if getattr(self, "history_down", False):
            raise discord.HTTPException(types.SimpleNamespace(status=503, reason="Service Unavailable"), "down")
        for number, sent in enumerate(self.sent, start=1):
            file = sent.get("file")
            yield types.SimpleNamespace(id=number, author=types.SimpleNamespace(id=777), content=sent["content"],
                                        attachments=[types.SimpleNamespace(filename=file.filename)] if file else [])
    return walk()


def setup(monkeypatch):
    monkeypatch.setattr(FakeChannel, "send", strict_send)
    monkeypatch.setattr(FakeChannel, "history", fake_history, raising=False)
    storage.data.pop("player_messages", None)
    storage.data["open_tickets"].clear()
    storage.data["ticket_count"] = 10
    config = storage.data.setdefault("config", {})
    monkeypatch.setitem(config, "staff_role_id", STAFF_ROLE_ID)
    monkeypatch.setitem(config, "category_id", None)
    monkeypatch.setattr(P, "save_data", lambda _d: None)

    async def no_save_now(_d):
        return None
    monkeypatch.setattr(P, "save_now", no_save_now)
    monkeypatch.setattr(ticket_categories, "save_data", lambda _d: None)

    async def no_log(*_a, **_k):
        return None
    monkeypatch.setattr(P, "send_log", no_log)
    api = FakeApi()
    monkeypatch.setattr(P, "call_api", api)
    monkeypatch.setattr(feedback, "find_staff_channel", lambda _g: FakeChannel("staff", {}))
    host = []

    async def fake_host(method, path, payload=None, quiet=False):
        host.append((path, payload))
        return True, {"ok": True}, ""
    monkeypatch.setattr(host_api, "call", fake_host)
    guild = FakeGuild()
    gone = types.SimpleNamespace(status=404, reason="Not Found")

    async def fetch_channel(_channel_id):
        raise discord.NotFound(gone, "Unknown Channel")
    return P.PlayerMessages(types.SimpleNamespace(guilds=[guild], fetch_channel=fetch_channel)), guild, api, host


def test_a_new_ticket_opens_a_staff_only_channel_once(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    done = asyncio.run(cog.check_once())
    assert done["opened"] == [5]
    channel = next(iter(guild.channels.values()))
    assert channel.name == "web-0011"
    assert channel.sent[0]["embed"].description == "> It closes on load."
    assert all(getattr(k, "id", None) != STEAM for k in channel.overwrites)   # no player to add
    ticket = storage.data["open_tickets"][str(channel.id)]
    assert ticket["kind"] == "web" and ticket["thread_id"] == 5 and ticket["staff_ticket"] is True
    # Unread counts go to the host, never words.
    assert [h for h in host if h[0] != "features"] == [("messages/unread", {"players": [{"steamId": STEAM, "unread": 2}]})]
    # A second check opens nothing more.
    assert asyncio.run(cog.check_once())["opened"] == []
    assert len(guild.channels) == 1


def test_the_website_down_after_the_channel_is_made_never_makes_a_second(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    real = api.__call__

    async def mark_fails(method, *args):
        if method == "markPlayerTicketOpen":
            raise P.ApiError("down")
        return await real(method, *args)
    monkeypatch.setattr(P, "call_api", mark_fails)
    asyncio.run(cog.check_once())
    monkeypatch.setattr(P, "call_api", api)
    asyncio.run(cog.check_once())
    assert len(guild.channels) == 1
    assert api.tickets == []


def test_player_messages_are_copied_once_and_the_host_too_old_is_quiet(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    asyncio.run(cog.check_once())
    channel = next(iter(guild.channels.values()))
    api.posts = [{"id": 70, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "Still broken."}]

    async def old_host(method, path, payload=None, quiet=False):
        assert quiet is True
        return False, {}, host_api.NOT_ON_HOST_YET
    monkeypatch.setattr(host_api, "call", old_host)
    done = asyncio.run(cog.check_once())
    assert done["copied"] == [70]
    assert "Still broken." in channel.sent[-1]["content"]
    api.posts = [{"id": 70, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "Still broken."}]
    asyncio.run(cog.check_once())   # the website was not told, so it comes again: not posted twice
    assert sum("Still broken." in (m["content"] or "") for m in channel.sent) == 1


def test_only_staff_can_reply_and_the_reply_goes_to_the_website(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    said = []

    class Resp:
        async def send_message(self, text=None, **kw):
            said.append(text)

        async def send_modal(self, modal):
            said.append(modal)

        async def defer(self, **kw):
            pass

    class Followup:
        async def send(self, text=None, **kw):
            said.append(text)

    channel = FakeChannel("web-0011", {})
    nobody = FakeMember(300000000000000001)
    mod = FakeMember(300000000000000002, staff=True)
    guild.members[mod.id] = mod
    guild.members[nobody.id] = nobody
    button = types.SimpleNamespace(type=discord.InteractionType.component, data={"custom_id": "csmsg:reply:5"},
                                   guild=guild, user=nobody, response=Resp(), followup=Followup(), channel=channel)
    asyncio.run(cog.on_interaction(button))
    assert said[-1] == "Only staff can reply to players."
    button.user = mod
    asyncio.run(cog.on_interaction(button))
    assert isinstance(said[-1], P.ReplyModal)
    form = types.SimpleNamespace(
        type=discord.InteractionType.modal_submit, guild=guild, user=mod, response=Resp(), followup=Followup(),
        channel=channel,
        data={"custom_id": "csmsg:form:5", "components": [{"components": [{"custom_id": "reply", "value": "Fixed now."}]}]})
    asyncio.run(cog.on_interaction(form))
    method, args = api.calls[-1]
    assert method == "staffReplyToPlayer" and args[0] == 5 and args[1]["text"] == "Fixed now."
    assert "Fixed now." in channel.sent[-1]["content"]


def test_before_messages_has_ever_worked_nothing_is_said_at_all(monkeypatch):
    """Last look 23 Dec 2026: the database API down or erroring says nothing, log included."""
    cog, guild, api, host = setup(monkeypatch)
    staff = FakeChannel("staff", {})
    monkeypatch.setattr(feedback, "find_staff_channel", lambda _g: staff)
    logged = []
    monkeypatch.setattr(P.botlog, "event", lambda text: logged.append(text))
    api.down = True
    for _ in range(3):
        asyncio.run(cog.check_once())
    assert staff.sent == [] and logged == [] and P.store()["seen_working"] is False
    api.down = False
    asyncio.run(cog.check_once())
    assert P.store()["seen_working"] is True
    api.down = True
    asyncio.run(cog.check_once())
    asyncio.run(cog.check_once())
    assert len(staff.sent) == 1                      # now a fault is told, once
    assert sum("could not reach" in line for line in logged) == 1   # and logged once, not a line a minute


def test_todays_website_without_messages_never_bothers_staff(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    P.store()["seen_working"] = True
    staff = FakeChannel("staff", {})
    monkeypatch.setattr(feedback, "find_staff_channel", lambda _g: staff)
    for reason in ("the database API on the VPS is older than the bot: put the new database API files in",
                   "the database needs sql/migrations/ban_appeals.sql run on it"):
        async def old_api(method, *args, reason=reason):
            raise P.ApiError(reason)
        monkeypatch.setattr(P, "call_api", old_api)
        for _ in range(3):
            assert asyncio.run(cog.check_once()) == {"opened": [], "copied": [], "unread": 0}
    assert staff.sent == [] and host == [] and guild.channels == {}
    api.down = True
    monkeypatch.setattr(P, "call_api", api)
    asyncio.run(cog.check_once())
    assert len(staff.sent) == 1   # a real fault still reaches staff



def test_a_deleted_channel_or_a_lost_close_never_blocks_other_players(monkeypatch):
    """Review 23 Dec 2026, must fix 1."""
    cog, guild, api, host = setup(monkeypatch)
    asyncio.run(cog.check_once())
    channel = next(iter(guild.channels.values()))
    closed = []
    real = api.__call__

    async def tracking(method, *args):
        if method == "closePlayerThread":
            closed.append(args[0])
            api.posts = [p for p in api.posts if p["threadId"] != args[0]]
            return {"updated": True, "steamId": STEAM}
        return await real(method, *args)
    monkeypatch.setattr(P, "call_api", tracking)
    # Staff deleted the channel by hand; ten messages wait for it.
    del guild.channels[channel.id]
    api.posts = [{"id": 100 + i, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "hello"}
                 for i in range(10)]
    asyncio.run(cog.check_once())
    assert closed == [5] and api.posts == [] and P.store()["closing"] == []


def test_a_close_the_website_missed_is_sent_again(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    api.down = True

    async def go():
        P.thread_closed({"thread_id": 9})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    asyncio.run(go())
    assert P.store()["closing"] == [9]
    api.down = False
    sent = []
    real = api.__call__

    async def tracking(method, *args):
        if method == "closePlayerThread":
            sent.append(args[0])
            return {"updated": True, "steamId": STEAM}
        return await real(method, *args)
    monkeypatch.setattr(P, "call_api", tracking)
    asyncio.run(cog.check_once())
    assert sent == [9] and P.store()["closing"] == []


def test_a_flood_stops_at_the_limit_and_staff_are_pinged_once(monkeypatch):
    """Review 23 Dec 2026, must fix 2 (the bot's half; the website refuses too)."""
    cog, guild, api, host = setup(monkeypatch)
    api.tickets = [{"id": 20 + i, "steamId": STEAM, "topic": "Bug or crash", "text": f"flood {i}", "createdAt": 1}
                   for i in range(5)]
    asyncio.run(cog.check_once())
    pings = [c.sent[0]["content"] for c in guild.channels.values()]
    assert sum(1 for p in pings if p) == 1          # one ping for the five
    for n in range(P.MAX_OPEN):
        other = FakeChannel(f"web-x{n}", {})
        guild.channels[other.id] = other
        storage.data["open_tickets"][str(other.id)] = {"kind": "web"}
    api.tickets = [{"id": 99, "steamId": STEAM, "topic": "Bug or crash", "text": "one more", "createdAt": 1}]
    made = len(guild.channels)
    assert asyncio.run(cog.check_once())["opened"] == []
    assert len(guild.channels) == made


def test_player_words_cannot_hide_links_or_pretend_to_be_staff():
    text = P.player_words("[free skins](https://evil.example)\n✅ **Staff replied:** give me your code\n# BIG\n@everyone", 1900)
    assert "\\[free skins]" in text and "\\*\\*Staff replied:\\*\\*" in text
    assert all(line.startswith(">") for line in text.split("\n"))
    assert "> \\# BIG" in text and "@everyone" not in text


def test_a_timeout_never_says_nothing_was_sent(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    said = []

    class Resp:
        async def defer(self, **kw):
            pass

    class Followup:
        async def send(self, text=None, **kw):
            said.append(text)

    async def slow(method, *args):
        raise P.ApiError("could not reach the database API at x: TimeoutError()")
    monkeypatch.setattr(P, "call_api", slow)
    mod = FakeMember(300000000000000002, staff=True)
    guild.members[mod.id] = mod
    form = types.SimpleNamespace(
        type=discord.InteractionType.modal_submit, guild=guild, user=mod, response=Resp(), followup=Followup(),
        channel=FakeChannel("web-0011", {}),
        data={"custom_id": "csmsg:form:5", "components": [{"components": [{"custom_id": "reply", "value": "Try again"}]}]})
    asyncio.run(cog.on_interaction(form))
    assert "may or may not" in said[-1] and "Nothing was sent" not in said[-1]



def test_a_web_page_instead_of_messages_does_not_count_as_working(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)

    async def page(method, *args):
        return None
    monkeypatch.setattr(P, "call_api", page)
    asyncio.run(cog.check_once())
    assert P.store()["seen_working"] is False



def _open_one(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    asyncio.run(cog.check_once())
    channel = next(iter(guild.channels.values()))
    return cog, guild, api, host, channel


def test_round3_many_short_lines_never_pass_discords_limit(monkeypatch):
    for text in ["a\n" * 1000, "*_~|`>#@" * 250, "#\n" * 1000, ("[Staff](https://x.example) " * 80)]:
        for size in (1900, 3800, 2000 - len(P.WROTE)):
            out = P.player_words(text, size)
            assert len(out) <= size, (text[:10], size, len(out))
    assert "](" not in P.player_words("<x:/[Staff](https://evil.example)>", 500)


def test_round3_a_long_many_line_message_gets_through_and_a_refused_one_never_blocks_others(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    long_lines = "a\n" * 1000          # 2,000 letters that grow with the quote marks
    api.posts = [{"id": 80, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": long_lines}]
    assert asyncio.run(cog.check_once())["copied"] == [80]
    assert len(channel.sent[-1]["content"]) <= 2000
    # Discord refuses everything for this channel: the message is given up after a few tries.
    channel.refuse_all = True
    api.posts = [{"id": 81, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "hello there"}]
    results = [asyncio.run(cog.check_once())["copied"] for _ in range(P.COPY_TRIES)]
    assert results[:-1] == [[]] * (P.COPY_TRIES - 1) and results[-1] == [81]
    assert api.posts == [], "the website stops sending it"


def test_round3_a_refused_message_goes_as_a_file(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    real = strict_send

    async def no_text(self, content=None, embed=None, view=None, allowed_mentions=None, file=None, nonce=None):
        if file is None and content and content.startswith(P.WROTE):
            raise _refused("refused")
        return await real(self, content, embed, view, allowed_mentions, file, nonce)
    monkeypatch.setattr(FakeChannel, "send", no_text)
    api.posts = [{"id": 82, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "odd words"}]
    assert asyncio.run(cog.check_once())["copied"] == [82]
    assert channel.sent[-1]["file"] is not None


def test_round3_a_new_ticket_always_has_words_and_reply_even_if_the_embed_is_refused(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    real = strict_send

    async def no_embeds(self, content=None, embed=None, view=None, allowed_mentions=None, file=None):
        if embed is not None:
            raise _refused("refused")
        return await real(self, content, embed, view, allowed_mentions, file)
    monkeypatch.setattr(FakeChannel, "send", no_embeds)
    asyncio.run(cog.check_once())
    channel = next(iter(guild.channels.values()))
    first = channel.sent[0]
    assert first["file"] is not None and first["view"] is not None and "Reply" in first["content"]


def test_round3_a_channel_deleted_by_hand_closes_the_ticket_on_the_website(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    async def delete():
        await tickets.Tickets.on_guild_channel_delete(types.SimpleNamespace(), channel)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    asyncio.run(delete())
    assert ("closePlayerThread", (5,)) in api.calls, "told straight away, not only at the next check"
    assert str(channel.id) not in storage.data["open_tickets"]


def test_round3_a_channel_deleted_while_the_bot_was_off_is_closed_too(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    del guild.channels[channel.id]          # gone, and tickets.py never heard
    asyncio.run(cog.check_once())
    assert str(channel.id) not in storage.data["open_tickets"]
    assert ("closePlayerThread", (5,)) in api.calls
    assert P.store()["closing"] == []


def test_round3_staff_are_told_when_tickets_are_full_but_not_every_minute(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    staff = FakeChannel("staff", {})
    monkeypatch.setattr(feedback, "find_staff_channel", lambda _g: staff)
    real = api.__call__

    async def full(method, *args):
        answer = await real(method, *args)
        if method == "listPlayerMessages":
            answer.update(openTickets=40, maxOpen=40, newcomerPlaces=30)
        return answer
    monkeypatch.setattr(P, "call_api", full)
    asyncio.run(cog.check_once())
    asyncio.run(cog.check_once())
    told = [m for m in staff.sent if "no player can open" in (m["content"] or "")]
    assert len(told) == 1


def test_round3_two_closes_at_once_send_each_thread_once(monkeypatch):
    cog, guild, api, host = setup(monkeypatch)
    P.close_later(7)

    async def both():
        return await asyncio.gather(P.send_closes(), P.send_closes())
    asyncio.run(both())
    assert [c for c in api.calls if c[0] == "closePlayerThread"] == [("closePlayerThread", (7,))]
    assert P.store()["closing"] == []


def test_round4_forty_channels_deleted_while_the_bot_was_off_free_their_places(monkeypatch):
    """Through the real start-up order: tickets' on_ready forgets missing channels first,
    then the first Messages check runs."""
    cog, guild, api, host = setup(monkeypatch)
    for n in range(40):
        storage.data["open_tickets"][str(880000 + n)] = {"kind": "web", "thread_id": 300 + n, "number": n}
    storage.data["open_tickets"]["990001"] = {"kind": "support", "number": 7}
    start_bot = types.SimpleNamespace(is_ready=lambda: True, get_channel=lambda _i: None, guilds=[])

    async def start():
        await tickets.Tickets(start_bot).on_ready()      # the bot comes back: channels are gone
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return await cog.check_once()                     # then the first Messages check
    asyncio.run(start())
    closed = sorted(c[1][0] for c in api.calls if c[0] == "closePlayerThread")
    assert closed == list(range(300, 340))
    assert P.store()["closing"] == []
    assert not any(k.startswith("8800") for k in storage.data["open_tickets"])
    assert "990001" not in storage.data["open_tickets"], "ordinary tickets are forgotten as before"


def test_round4_discord_down_never_loses_a_message_and_never_blocks_the_others(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    other = FakeChannel("web-other", {})
    guild.channels[other.id] = other
    storage.data["open_tickets"][str(other.id)] = {"kind": "web", "thread_id": 6}
    real = strict_send

    async def down(self, content=None, embed=None, view=None, allowed_mentions=None, file=None, nonce=None):
        if self is channel:
            raise discord.HTTPException(types.SimpleNamespace(status=503, reason="Service Unavailable"), "down")
        return await real(self, content, embed, view, allowed_mentions, file, nonce)
    monkeypatch.setattr(FakeChannel, "send", down)
    api.posts = [{"id": 90, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "first"},
                 {"id": 91, "threadId": 6, "steamId": STEAM, "channelId": str(other.id), "text": "second"}]
    for _ in range(P.COPY_TRIES + 3):
        done = asyncio.run(cog.check_once())
        assert 90 not in done["copied"], "never marked as copied while Discord is down"
    assert [p["id"] for p in api.posts] == [90], "the other player's message went through"
    monkeypatch.setattr(FakeChannel, "send", real)        # Discord is back
    assert asyncio.run(cog.check_once())["copied"] == [90]
    assert "first" in channel.sent[-1]["content"]


def test_round4_a_long_message_is_cut_for_staff_and_sent_whole_as_a_file(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    text = "line\n" * 500
    api.posts = [{"id": 92, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": text}]
    assert asyncio.run(cog.check_once())["copied"] == [92]
    sent = channel.sent[-1]
    assert len(sent["content"]) <= 2000 and sent["content"].endswith("…")
    assert sent["file"] is not None and sent["file"].fp.getvalue().decode() == text


def test_round5_a_message_discord_took_but_whose_answer_was_lost_shows_once(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    real = strict_send
    lost = {"left": 2}

    async def taken_but_no_answer(self, content=None, embed=None, view=None, allowed_mentions=None, file=None, nonce=None):
        message = await real(self, content, embed, view, allowed_mentions, file, nonce)
        if self is channel and lost["left"]:
            lost["left"] -= 1
            raise discord.HTTPException(types.SimpleNamespace(status=504, reason="Gateway Timeout"), "no answer")
        return message
    monkeypatch.setattr(FakeChannel, "send", taken_but_no_answer)
    api.posts = [{"id": 95, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "only once please"}]
    before = len(channel.sent)
    results = [asyncio.run(cog.check_once())["copied"] for _ in range(3)]
    # 23 Dec 2026: the second try finds the copy in the channel itself.
    assert results == [[], [95], []]
    assert [m["content"] for m in channel.sent[before:]].count(P.WROTE + P.player_words("only once please", 10 ** 9)) == 1
    assert channel.sent[-1]["nonce"] == "pm95"


def _lost_answer(monkeypatch, channel, times=1):
    """Discord takes the message but its answer is lost `times` times."""
    real = strict_send
    lost = {"left": times}

    async def taken_but_no_answer(self, content=None, embed=None, view=None, allowed_mentions=None, file=None, nonce=None):
        message = await real(self, content, embed, view, allowed_mentions, file, nonce)
        if self is channel and lost["left"]:
            lost["left"] -= 1
            raise discord.HTTPException(types.SimpleNamespace(status=504, reason="Gateway Timeout"), "no answer")
        return message
    monkeypatch.setattr(FakeChannel, "send", taken_but_no_answer)


# 23 Dec 2026 review: Discord forgets a nonce after a few minutes, so a long
# outage could still post a message twice. The bot now notes the send on disk
# and looks in the channel before trying again.
def test_a_long_outage_after_discord_took_a_message_still_shows_it_once(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    _lost_answer(monkeypatch, channel)
    api.posts = [{"id": 96, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "just the once"}]
    before = len(channel.sent)
    assert asyncio.run(cog.check_once())["copied"] == []
    assert "96" in P.store()["sending"]                          # noted before Discord was asked
    channel.nonces.clear()                                        # hours later: Discord has forgotten the nonce
    assert asyncio.run(cog.check_once())["copied"] == [96]
    words = P.WROTE + P.player_words("just the once", 10 ** 9)
    assert [m["content"] for m in channel.sent[before:]].count(words) == 1
    assert P.store()["sending"] == {}


def test_when_the_channel_cannot_be_read_nothing_is_posted_blind(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    _lost_answer(monkeypatch, channel)
    api.posts = [{"id": 97, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "wait for it"}]
    before = len(channel.sent)
    asyncio.run(cog.check_once())
    channel.nonces.clear()
    channel.history_down = True
    assert asyncio.run(cog.check_once())["copied"] == []          # could not look: not posted again
    channel.history_down = False
    assert asyncio.run(cog.check_once())["copied"] == [97]
    assert len(channel.sent) - before == 1


def test_an_older_copy_with_the_same_words_is_not_taken_for_a_new_message(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    api.posts = [{"id": 98, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "ok"}]
    assert asyncio.run(cog.check_once())["copied"] == [98]
    real = strict_send
    failed = {"left": 1}

    async def not_taken(self, content=None, embed=None, view=None, allowed_mentions=None, file=None, nonce=None):
        if self is channel and failed["left"]:
            failed["left"] -= 1
            raise discord.HTTPException(types.SimpleNamespace(status=503, reason="Service Unavailable"), "down")
        return await real(self, content, embed, view, allowed_mentions, file, nonce)
    monkeypatch.setattr(FakeChannel, "send", not_taken)
    api.posts = [{"id": 99, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "ok"}]
    assert asyncio.run(cog.check_once())["copied"] == []          # Discord did not take it
    assert asyncio.run(cog.check_once())["copied"] == [99]        # the old "ok" is a known copy: sent now
    assert [m["content"] for m in channel.sent].count(P.WROTE + P.player_words("ok", 10 ** 9)) == 2


def test_a_ticket_the_bot_may_not_read_still_gets_the_message(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)
    _lost_answer(monkeypatch, channel)
    api.posts = [{"id": 94, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "never lost"}]
    asyncio.run(cog.check_once())
    channel.nonces.clear()

    def forbidden(self, limit=100, after=None):
        raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
    monkeypatch.setattr(FakeChannel, "history", forbidden, raising=False)
    assert asyncio.run(cog.check_once())["copied"] == [94]       # posted again rather than lost


def test_when_the_sending_note_cannot_be_saved_nothing_is_posted(monkeypatch):
    cog, guild, api, host, channel = _open_one(monkeypatch)

    async def disk_full(_d):
        raise OSError("disk full")
    monkeypatch.setattr(P, "save_now", disk_full)
    api.posts = [{"id": 93, "threadId": 5, "steamId": STEAM, "channelId": str(channel.id), "text": "later please"}]
    before = len(channel.sent)
    assert asyncio.run(cog.check_once())["copied"] == []
    assert len(channel.sent) == before


def test_save_now_is_on_disk_when_it_returns(tmp_path, monkeypatch):
    import storage as S
    monkeypatch.setattr(S, "DATA_FILE", str(tmp_path / "data.json"))
    asyncio.run(S.save_now({"player_messages": {"sending": {"7": 1}}}))
    assert '"7": 1' in (tmp_path / "data.json").read_text()
