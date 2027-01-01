"""22 Dec 2026. /cs ticket export (cogs/ticket_export.py): closed tickets in
one file with every name hidden. Made-up ids and names only: this file goes
to GitHub."""
import asyncio
import io
import json
import os
import sys
import types
import zipfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord  # noqa: E402
import pytest  # noqa: E402

import storage  # noqa: E402
from cogs import ticket_export as X  # noqa: E402

PLAYER = 111111111111111111
STAFF = 222222222222222222
LEFT = 333333333333333333      # a player who has since left the server
BOT = 999999999999999999
ZEBRA = 666666666666666666   # in the server, never opens a ticket here
DAY = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


def embed_message(when, title, fields=(), description=None, attachments=()):
    embed = discord.Embed(title=title, description=description)
    for name, value in fields:
        embed.add_field(name=name, value=value)
    return types.SimpleNamespace(created_at=when, embeds=[embed], attachments=list(attachments))


def transcript(number, opener, closer, when, lines, *, rating=None, kind="Launcher problem", problem=None,
               reason="Fixed by reinstalling"):
    """The messages the bot posts on close, in its current format."""
    closed = [("Ticket", f"#{number:04d}"), ("Closed by", f"<@{closer}>"),
              ("Support rating", f"★★★★☆ {rating} out of 5" if rating else "Asked for in a DM (closed by staff)"),
              ("Reason", reason)]
    header = [("Opened by", f"<@{opener}>"), ("Closed by", f"<@{closer}>"), ("Reason", reason)]
    if rating:
        header.append(("Support rating", f"★★★★☆ {rating} out of 5"))
    if kind:
        header.append(("Kind of problem", kind))
    if problem:
        header.append(("The problem", problem))
    header += [("Opened", (when - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M UTC")),
               ("Closed", when.strftime("%Y-%m-%d %H:%M UTC")), ("Duration", "1:00:00")]
    return [
        embed_message(when, "Ticket Closed", closed),
        embed_message(when, f"Ticket Transcript #{number:04d}", header),
        embed_message(when, "Transcript Part 1", description="\n".join(lines)),
    ]


def opened(number, opener, when, title="Ticket Opened", kind="Launcher problem"):
    return [embed_message(when, title, [("Ticket", f"#{number:04d}"), ("Opened by", f"<@{opener}>"),
                                        ("Channel", "<#444444444444444444>"), ("Kind of problem", kind)])]


class FakeChannel:
    def __init__(self, messages, mention="#ticket-logs"):
        self.messages = messages
        self.mention = mention
        self.asked = None

    def history(self, limit=None, after=None, before=None, oldest_first=True):
        self.asked = (limit, after, before)

        async def gen():
            count = 0
            for m in self.messages:
                if after and m.created_at <= after:
                    continue
                if before and m.created_at >= before:
                    continue
                if limit is not None and count >= limit:
                    return
                count += 1
                yield m
        return gen()


def people():
    return {
        PLAYER: X.Person(["frostbyte_77", "Frosty Boi"]),
        STAFF: X.Person(["modmike"], staff=True),
        BOT: X.Person(["CS:GO Project"], bot=True),
        ZEBRA: X.Person(["zebra_sniper"]),
    }


def standard_log():
    msgs = []
    msgs += opened(42, PLAYER, DAY - timedelta(hours=1))
    msgs += transcript(42, PLAYER, STAFF, DAY, [
        f"**[17:00] CS:GO Project:** <@{PLAYER}> <@&555555555555555555>",
        "**[17:01] frostbyte_77:** my launcher crashes on start, ip 81.2.69.160 email frosty@example.com",
        "my steam is https://steamcommunity.com/id/frostyboi and id 76561198000000001",
        r"**[17:02] modmike:** send C:\Users\FrostyReal\AppData\Local\CSGO Project\logs please frostbyte_77",
        "**[17:03] Frosty Boi:** done, also zebra_sniper had the same, ask @zebra_sniper",
        "**[17:04] modmike:** game version 1.38.8.1 is fine, discord id 444444444444444444",
    ], rating=4, problem="Launcher closes, my name is frostbyte_77")
    # an old ticket from before ratings and kinds, whose player has left
    msgs += [embed_message(DAY + timedelta(days=1), "Ticket Transcript #0007", [
        ("Opened by", f"<@{LEFT}>"), ("Closed by", f"<@{STAFF}>"), ("Reason", "Old ticket"),
        ("Opened", "2026-12-11 10:00 UTC"), ("Closed", "2026-12-11 11:00 UTC"), ("Duration", "1:00:00")]),
        embed_message(DAY + timedelta(days=1), "Transcript Part 1", description="\n".join([
            "**[10:00] CS:GO Project:** hello",
            "**[10:01] gonePlayer#1234:** cannot buy a case, I'm gonePlayer",
            "**[10:02] modmike:** fixed now gonePlayer",
        ]))]
    # rated later by DM
    msgs.append(embed_message(DAY + timedelta(days=2), "Ticket Rated", [
        ("Ticket", "#0007"), ("Rated by", f"<@{LEFT}>"), ("Support rating", "★★★★★ 5 out of 5")]))
    # still open: must not be in the export
    msgs += opened(50, ZEBRA, DAY + timedelta(days=3))
    return msgs


def entries_of(msgs):
    return run(X.read_log(FakeChannel(msgs), None, None))[0]


def export(msgs, **kw):
    return X.make_export(entries_of(msgs), people(), bot_id=BOT, bot_names=["CS:GO Project"],
                         made_at=DAY + timedelta(days=5), **kw)


# ------------------------------------------------------------

def test_every_closed_ticket_is_rebuilt_with_its_details():
    _, tickets, summary = export(standard_log())
    assert [t["number"] for t in tickets] == [42, 7]
    first = tickets[0]
    assert first["type"] == "Launcher problem"
    assert first["opened"] == "2026-12-10 17:00 UTC" and first["closed"] == "2026-12-10 18:00 UTC"
    assert first["close_reason"] == "Fixed by reinstalling"
    assert first["rating"] == 4
    assert first["opened_by"] == "Player 1" and first["closed_by"] == "Staff 1"
    assert len(first["messages"]) == 5
    assert summary["tickets"] == 2 and summary["rated"] == 2 and summary["average_rating"] == 4.5


def test_old_transcripts_without_newer_fields_still_work_and_take_a_later_rating():
    _, tickets, _ = export(standard_log())
    old = tickets[1]
    assert old["type"] == "Support"
    assert old["rating"] == 5
    assert old["opened"] == "2026-12-11 10:00 UTC"


def test_names_ids_and_details_never_reach_the_file():
    text, tickets, _ = export(standard_log())
    whole = text + json.dumps(tickets)
    for secret in ["frostbyte", "Frosty", "modmike", "zebra_sniper", "gonePlayer", str(PLAYER), str(STAFF),
                   str(LEFT), "444444444444444444", "555555555555555555", "81.2.69.160", "frosty@example.com",
                   "76561198000000001", "steamcommunity", "FrostyReal", "CS:GO Project:"]:
        assert secret not in whole, secret
    assert "[IP address]" in text and "[e-mail]" in text and "[profile link]" in text and "[Steam ID]" in text
    assert r"C:\Users\[user]\AppData" in text
    assert "1.38.8.1" in text      # a game version is not an address


def test_one_person_keeps_one_stand_in_everywhere():
    _, tickets, _ = export(standard_log())
    lines = {(m["from"], m["text"]) for t in tickets for m in t["messages"]}
    authors = [m["from"] for m in tickets[0]["messages"]]
    assert authors == ["Bot", "Player 1", "Staff 1", "Player 1", "Staff 1"]
    assert any("please Player 1" in text for _, text in lines)
    # the player who left is the opener of ticket 7, and keeps that stand-in in the text
    old = tickets[1]
    assert old["opened_by"] == "Player 2"
    assert [m["from"] for m in old["messages"]] == ["Bot", "Player 2", "Staff 1"]
    assert "fixed now Player 2" in old["messages"][2]["text"]
    # a server member named in the text, who is not in any ticket, gets a stand-in too
    assert "also Player 3 had the same, ask @Player 3" in tickets[0]["messages"][3]["text"]


def test_date_range_uses_the_closing_day():
    _, tickets, _ = export(standard_log(), start=datetime(2026, 12, 11, tzinfo=timezone.utc),
                           end=datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert [t["number"] for t in tickets] == [7]


def test_crash_and_unlock_tickets_get_their_type_from_the_open_entry():
    msgs = opened(9, PLAYER, DAY - timedelta(minutes=5), title="Crash Ticket Opened (from the launcher)", kind=None)
    msgs[0].embeds[0].remove_field(3)
    msgs += transcript(9, PLAYER, STAFF, DAY, ["**[17:59] frostbyte_77:** it crashed"], kind=None)
    _, tickets, _ = export(msgs)
    assert tickets[0]["type"] == "Crash ticket (from the launcher)"


def test_a_ticket_number_used_again_after_a_reset_is_two_tickets():
    msgs = transcript(1, PLAYER, STAFF, DAY, ["**[17:00] frostbyte_77:** one"])
    msgs += transcript(1, ZEBRA, STAFF, DAY + timedelta(days=1), ["**[17:00] zebra_sniper:** two"])
    _, tickets, _ = export(msgs)
    assert len(tickets) == 2 and tickets[0]["messages"][0]["text"] == "one"


def test_a_close_with_no_transcript_is_kept_and_says_so():
    msgs = transcript(3, PLAYER, STAFF, DAY, [])[:1]
    text, tickets, _ = export(msgs)
    assert tickets[0]["transcript_found"] is False
    assert "No transcript was saved" in text


def test_old_transcript_files_attached_to_log_messages_are_read():
    class Attachment:
        filename = "transcript-0012.html"
        size = 200

        async def read(self):
            return ("<html><body><p>[2026-01-02 10:00] oldname: my <b>game</b> will not start</p>"
                    "<p>[2026-01-02 10:05] modmike: reinstall please oldname</p></body></html>").encode()
    msgs = [embed_message(DAY, "Ticket closed by another bot", attachments=[Attachment()])]
    msgs[0].embeds = []
    text, tickets, _ = export(msgs)
    assert tickets[0]["number"] == 12
    assert tickets[0]["type"] == "Older transcript file"
    assert "oldname" not in text and "modmike" not in text
    assert "game will not start" in text


def test_reading_stops_at_the_message_cap_and_says_so():
    msgs = [embed_message(DAY + timedelta(seconds=i), "Something else") for i in range(30)]
    entries, stopped = run(X.read_log(FakeChannel(msgs), None, None, max_messages=10))
    assert stopped == "messages" and len(entries) == 10


def test_reading_stops_after_the_time_limit():
    msgs = [embed_message(DAY + timedelta(seconds=i), "Something else") for i in range(1000)]
    ticks = iter(range(0, 100000, 100))
    entries, stopped = run(X.read_log(FakeChannel(msgs), None, None, time_limit=5, clock=lambda: next(ticks)))
    assert stopped == "time" and len(entries) < 1000


def test_thousands_of_tickets_are_handled():
    msgs = []
    for n in range(1, 2001):
        msgs += transcript(n, PLAYER if n % 2 else ZEBRA, STAFF, DAY + timedelta(minutes=n),
                           [f"**[17:00] frostbyte_77:** problem number {n} with the launcher",
                            "**[17:01] modmike:** try again"], rating=(n % 5) + 1)
    text, tickets, summary = export(msgs)
    assert summary["tickets"] == 2000
    assert "frostbyte" not in text and "modmike" not in text
    body, name = X.pack(text, tickets, summary, "tickets", 8_000_000)
    assert name.endswith(".txt") or zipfile.ZipFile(io.BytesIO(body)).namelist()


def test_big_exports_are_zipped_with_a_json_copy():
    text, tickets, summary = export(standard_log())
    body, name = X.pack(text, tickets, summary, "tickets x", limit=100)
    assert name == "tickets x.zip"
    with zipfile.ZipFile(io.BytesIO(body)) as zipped:
        assert sorted(zipped.namelist()) == ["tickets x.json", "tickets x.txt"]
        assert json.loads(zipped.read("tickets x.json"))["summary"]["tickets"] == 2


def test_parse_day():
    assert X.parse_day("2026-12-01") == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert X.parse_day("01/12/2026") == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert X.parse_day("") is None
    with pytest.raises(ValueError):
        X.parse_day("yesterday")


# ------------------------------------------------------------
# The command itself
# ------------------------------------------------------------

class Response:
    def __init__(self):
        self.sent = []
        self.deferred = None

    async def send_message(self, text, ephemeral=False):
        self.sent.append((text, ephemeral))

    async def defer(self, ephemeral=False, thinking=False):
        self.deferred = ephemeral


class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, text, ephemeral=False, file=None):
        self.sent.append((text, ephemeral, file))


def interaction(channel, admin=True, user_id=777):
    member = types.SimpleNamespace(id=user_id, name="admin_person", guild_permissions=types.SimpleNamespace(
        administrator=admin))
    me = types.SimpleNamespace(id=BOT, name="CS:GO Project", display_name="CS:GO Project")
    guild = types.SimpleNamespace(get_channel=lambda i: channel if i == 12345 else None, members=[], me=me,
                                  filesize_limit=8_000_000)
    return types.SimpleNamespace(guild=guild, user=member, response=Response(), followup=Followup(),
                                 channel=types.SimpleNamespace(id=1))


@pytest.fixture
def log_channel(monkeypatch):
    monkeypatch.setitem(storage.data["config"], "ticket_log_channel_id", 12345)
    X._last_run.clear()
    return FakeChannel(standard_log())


def test_command_sends_the_file_privately_to_the_admin(log_channel):
    it = interaction(log_channel)
    run(X.export_command(it, "2026-12-01", "2026-12-20"))
    assert it.response.deferred is True
    text, ephemeral, file = it.followup.sent[0]
    assert ephemeral is True and file is not None
    assert file.filename == "tickets 2026-12-01 to 2026-12-20.txt"
    body = file.fp.read().decode()
    assert "Ticket #0042" in body and "frostbyte" not in body
    assert "2 closed tickets" in text
    # read a month before the start (for the opening entries) and two weeks after the end (late ratings)
    _, after, before = log_channel.asked
    assert after == datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert before == datetime(2026, 12, 21, tzinfo=timezone.utc) + timedelta(days=14)


def test_command_is_for_admins_only(log_channel):
    it = interaction(log_channel, admin=False)
    run(X.export_command(it, None, None))
    assert it.response.sent == [("Only admins can export tickets.", True)]
    assert not it.followup.sent


def test_command_waits_between_exports_for_the_same_admin(log_channel):
    run(X.export_command(interaction(log_channel), None, None))
    again = interaction(log_channel)
    run(X.export_command(again, None, None))
    assert "a moment ago" in again.response.sent[0][0] and again.response.sent[0][1] is True
    other_admin = interaction(log_channel, user_id=778)
    run(X.export_command(other_admin, None, None))
    assert other_admin.followup.sent


def test_command_refuses_a_second_export_at_the_same_time(log_channel):
    async def both():
        await X._running.acquire()
        try:
            it = interaction(log_channel)
            await X.export_command(it, None, None)
            return it
        finally:
            X._running.release()
    it = run(both())
    assert "Another export" in it.response.sent[0][0]


def test_command_explains_bad_days_and_a_missing_log_channel(log_channel, monkeypatch):
    it = interaction(log_channel)
    run(X.export_command(it, "tuesday", None))
    assert "2026-12-01" in it.response.sent[0][0]
    it = interaction(log_channel)
    run(X.export_command(it, "2026-12-20", "2026-12-01"))
    assert "before the end" in it.response.sent[0][0]
    monkeypatch.setitem(storage.data["config"], "ticket_log_channel_id", None)
    it = interaction(log_channel)
    run(X.export_command(it, None, None))
    assert "/cs setlogs" in it.response.sent[0][0]


def test_command_is_under_the_ticket_group_for_admins():
    from cogs import tickets
    command = tickets.ticket_group.get_command("export")
    assert command is not None
    assert [p.name for p in command.parameters] == ["start", "end"]
    assert all(not p.required for p in command.parameters)


# ------------------------------------------------------------
# Round 2 (22 Dec 2026): the reviewer's cases
# ------------------------------------------------------------

MORE = {
    5000000000000000001: X.Person(["zebra_sniper", "Zebra The Great"]),
    5000000000000000002: X.Person(["jo"]),
    5000000000000000003: X.Person(["driver"]),
    5000000000000000004: X.Person(["\u0441\u0430\u0448\u0430_pro", "\u0421\u0430\u0448\u0430 \u041f\u0440\u043e"]),
    5000000000000000005: X.Person(["kingpin", "\U0001f451King\U0001f451"]),
    5000000000000000006: X.Person(["ismail_c", "Ismail Can"]),
    5000000000000000007: X.Person(["veli99", "\u0130smet Han"]),
    5000000000000000008: X.Person(["dotty."]),
}


def everyone():
    found = people()
    found.update(MORE)
    return found


def one_ticket(lines, opener=PLAYER, cast=None, extra=()):
    msgs = transcript(1, opener, STAFF, DAY, lines) + list(extra)
    return X.make_export(entries_of(msgs), cast or everyone(), bot_id=BOT, bot_names=["CS:GO Project"],
                         made_at=DAY)


def said(text, author="frostbyte_77", opener=PLAYER):
    _, tickets, _ = one_ticket([f"**[17:01] {author}:** {text}"], opener)
    return tickets[0]["messages"][0]["text"]


@pytest.mark.parametrize("text, secret", [
    ("C:\\Users\\John Smith\\AppData\\x.log", "smith"),
    ("C:/Users/John Smith/x", "smith"),
    ("Users\\JohnS\\Desktop\\gc_log.txt", "johns"),
    ("%5CUsers%5CJohnS", "johns"),
    ("/home/johns/.steam", "johns"),
    ("steamcommunity.com/id/realjohn", "realjohn"),
    ("https://m.faceit.com/en/players/realjohn", "realjohn"),
    ("https://s.team/p/abcd-realjohn", "realjohn"),
    ("https://facebook.com/realjohn", "realjohn"),
    ("U:1:123456", "123456"),
    ("[U:1:123456]", "123456"),
    ("friend code ABCDE-FGHJ", "abcde"),
    ("ip81.2.69.160", "81.2.69"),
    ("ip:81.2.69.160:27015", "81.2.69"),
    ("version 81.2.69.160", "81.2.69"),
    ("81.2.69.160_", "81.2.69"),
    ("2a02:c7c:1234::1", "2a02"),
    ("john@localhost", "john"),
    ("mailto:john@x.com", "john"),
    ("see frostbyte_77.dmp", "frostbyte"),
    ("frostbyte_77_crash.txt", "frostbyte"),
    ("_frostbyte_77_", "frostbyte"),
    ("frostbyte\\_77", "frostbyte"),
    ("hi Frosty", "frosty"),
    ("frosty-boi", "frosty"),
    ("ask Zebra The Great", "zebra"),
    ("ask zebra_sniper", "zebra"),
    ("\u0421\u0430\u0448\u0430 \u041f\u0440\u043e said", "\u0441\u0430\u0448\u0430"),
    ("\U0001f451King\U0001f451 said", "\U0001f451"),
])
def test_details_the_reviewer_found_are_hidden(text, secret):
    assert secret not in said(text).lower()


def test_a_game_version_is_not_an_address():
    assert said("game 1.38.8.1 and launcher 2.4.6") == "game 1.38.8.1 and launcher 2.4.6"


def test_short_dotted_and_turkish_names_of_the_ticket_people_are_hidden():
    assert said("I am jo", author="jo", opener=5000000000000000002) == "I am Player 1"
    assert "dotty" not in said("i am dotty.", author="dotty.", opener=5000000000000000008)
    assert "smet" not in said("\u0130smet Han here", author="veli99", opener=5000000000000000007).lower()
    text = said("\u0131smail can / \u0130smail Can / ISMAIL CAN", author="ismail_c", opener=5000000000000000006)
    assert "smail" not in text.lower()


def test_turkish_letters_never_fail_the_export():
    # a name with a space and an i, typed with the dotless i (this used to stop the whole export)
    _, tickets, summary = one_ticket(["**[17:01] frostbyte_77:** ask \u0131smail can about it"])
    assert summary["tickets"] == 1 and summary["skipped_tickets"] == 0


def test_an_everyday_word_that_is_a_member_name_stays_readable():
    assert said("my driver is old") == "my driver is old"
    assert said("ask jo") == "ask jo"     # a short plain name of someone not in this ticket is left alone


def test_values_across_the_4000_letter_cut_are_hidden():
    for line, secret, cut in [
        ("**[17:01] frostbyte_77:** mail john.smith@gmail.com ok", "john.smith@gmail.com", 12),
        ("**[17:01] frostbyte_77:** hi\n**[17:02] zebra_sniper:** hello", "zebra_sniper", 6),
        ("**[17:01] frostbyte_77:** id 76561198000000001", "76561198000000001", 9),
        ("**[17:01] frostbyte_77:** ip 81.2.69.160", "81.2.69.160", 6),
    ]:
        # a full 4,000 letter first part, cut in the middle of the secret, as the bot really does
        first = transcript(1, PLAYER, STAFF, DAY, [line])[2].embeds[0].description
        head = "**[16:00] modmike:** "
        filler = head + "y" * (4000 - (first.index(secret) + cut) - len(head) - 1)
        msgs = transcript(1, PLAYER, STAFF, DAY, [filler, line])
        full = msgs[2].embeds[0].description
        at = full.index(secret) + cut
        assert at == 4000
        msgs[2].embeds[0].description = full[:at]
        msgs.append(embed_message(DAY, "Transcript Part 2", description=full[at:]))
        text, tickets, _ = X.make_export(entries_of(msgs), everyone(), bot_id=BOT, made_at=DAY)
        assert secret not in json.dumps(tickets) and secret not in text, secret
        assert secret[:5] not in json.dumps(tickets[0]["messages"]), secret


def test_launcher_and_steam_names_saved_for_players_are_hidden():
    cast = everyone()
    X.add_saved_names(cast, {str(PLAYER): {"cs_name": "FrostLauncher", "steam_name": "Frosty On Steam"},
                             str(LEFT): {"cs_name": "GoneLauncherName", "steam_name": None},
                             "not a number": {"cs_name": "x"}})
    _, tickets, _ = one_ticket(["**[17:01] frostbyte_77:** my launcher name is FrostLauncher, steam Frosty On Steam",
                                "**[17:02] modmike:** GoneLauncherName had this too"], cast=cast)
    text = json.dumps(tickets)
    assert "FrostLauncher" not in text and "On Steam" not in text and "GoneLauncherName" not in text


def test_renamed_and_departed_people_are_never_shown_as_staff():
    _, tickets, _ = one_ticket(["**[17:01] oldfrosty:** hi", "**[17:02] goneguy:** yes oldfrosty and goneguy",
                                "**[17:03] frostbyte_77:** z"])
    authors = [m["from"] for m in tickets[0]["messages"]]
    assert authors == ["Player 2", "Player 3", "Player 1"]
    assert tickets[0]["messages"][1]["text"] == "yes Player 2 and Player 3"


def test_a_renamed_opener_is_matched_by_their_place_in_the_ticket():
    _, tickets, _ = one_ticket(["**[17:01] newname_9:** hi I am newname_9", "**[17:02] modmike:** ok"])
    assert [m["from"] for m in tickets[0]["messages"]] == ["Player 1", "Staff 1"]
    assert tickets[0]["messages"][0]["text"] == "hi I am Player 1"


def test_old_files_in_a_layout_it_cannot_read_are_left_out_and_counted():
    class Attachment:
        def __init__(self, name, text):
            self.filename, self.body, self.size = name, text.encode(), len(text)

        async def read(self):
            return self.body
    files = [Attachment("transcript-1.html", "<div>goneguy</div><div>12/01/2026 10:00</div><div>hello</div>"),
             Attachment("ticket-2.txt", "goneguy \u2014 10:00\nhello\n[10:01] bobby: thx goneguy"),
             Attachment("ticket-3.json", '[{"author": "goneguy"}]')]
    msgs = [embed_message(DAY, "x", attachments=files)]
    msgs[0].embeds = []
    text, tickets, summary = X.make_export(entries_of(msgs), everyone(), bot_id=BOT, made_at=DAY)
    assert tickets == [] and "goneguy" not in text
    assert summary["skipped_files"] == 3          # the .json is counted but never even read
    assert "Left out: 3 old transcript files" in text


def test_one_odd_ticket_is_left_out_and_counted(monkeypatch):
    real = X._messages

    def broken(ticket):
        if ticket["number"] == 7:
            raise KeyError("odd")
        return real(ticket)
    monkeypatch.setattr(X, "_messages", broken)
    text, tickets, summary = export(standard_log())
    assert [t["number"] for t in tickets] == [42]
    assert summary["skipped_tickets"] == 1 and "Left out: 1 tickets" in text


def test_the_file_says_hiding_is_not_perfect():
    text, _, _ = export(standard_log())
    assert "HIDING IS NOT PERFECT" in text.splitlines()[2]


def test_hiding_stops_at_the_deadline_and_says_so():
    ticks = iter(range(0, 10_000, 10))
    text, tickets, summary = X.make_export(entries_of(standard_log()), people(), bot_id=BOT, made_at=DAY,
                                           deadline=15, clock=lambda: next(ticks))
    assert summary["stopped"] is True and "NOT COMPLETE" in text and len(tickets) < 2


def test_many_different_players_stay_fast_and_long_runs_are_linear():
    import random
    import time as clock
    random.seed(1)
    words = "my game launcher crashes when loading a map since the update please help".split()
    cast = {10 ** 17 + i: X.Person([f"user_{i}x", f"Nick Name {i}"]) for i in range(3000)}
    cast[STAFF] = X.Person(["modmike"], staff=True)
    msgs = []
    for n in range(1, 801):
        lines = [f"**[17:{j:02d}] user_{n % 400}x:** " + " ".join(random.choices(words, k=30)) for j in range(18)]
        msgs += transcript(n, 10 ** 17 + n % 400, STAFF, DAY + timedelta(minutes=n), lines, rating=3)
    entries = entries_of(msgs)
    began = clock.perf_counter()
    text, _, summary = X.make_export(entries, cast)
    assert summary["tickets"] == 800 and "user_1x" not in text
    assert clock.perf_counter() - began < 20     # about 2.5 s here; the first version took over 20
    began = clock.perf_counter()
    X.Hider({}).hide("a" * 40000 + "@" + "b" * 40000)
    assert clock.perf_counter() - began < 1


def test_a_failed_export_does_not_start_the_wait(log_channel, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("made up failure")
    monkeypatch.setattr(X, "make_export", boom)
    it = interaction(log_channel)
    run(X.export_command(it, None, None))
    assert "failed" in it.followup.sent[0][0]
    monkeypatch.undo()
    monkeypatch.setitem(storage.data["config"], "ticket_log_channel_id", 12345)
    again = interaction(log_channel)
    run(X.export_command(again, None, None))
    assert again.followup.sent and again.followup.sent[0][2] is not None


def test_an_expired_private_reply_goes_by_dm(log_channel):
    class Expired(Followup):
        async def send(self, text, ephemeral=False, file=None):
            raise discord.NotFound(types.SimpleNamespace(status=404, reason="Unknown Webhook"), "expired")
    it = interaction(log_channel)
    it.followup = Expired()
    dms = []

    async def dm(text, file=None):
        dms.append((text, file))
    it.user.send = dm
    run(X.export_command(it, None, None))
    assert dms and "by DM" in dms[0][0] and dms[0][1] is not None


# ------------------------------------------------------------
# Round 3 (22 Dec 2026): the reviewer's second set, and more
# ------------------------------------------------------------

def cast3():
    found = everyone()
    found.update({10 ** 17 + 1: X.Person(["realjohnsmith"]), 10 ** 17 + 3: X.Person(["amandajones", "Amanda"]),
                  10 ** 17 + 4: X.Person(["crashfixer"]), 10 ** 17 + 5: X.Person(["Update"])})
    return found


def said3(text):
    _, tickets, _ = one_ticket([f"**[17:01] frostbyte_77:** {text}"], cast=cast3())
    return tickets[0]["messages"][0]["text"]


@pytest.mark.parametrize("text, secret", [
    ("realjohnsmith had the same bug", "realjohnsmith"),
    ("amandajones told me", "amandajones"),
    ("modmike helped me", "modmike"),
    ("crash_zebra_sniper.dmp", "zebra"),
    ("dump_zebra_sniper_2.mdmp", "zebra"),
    ("my ip is 1.52.33.14", "1.52.33.14"),
    ("connect 1.171.20.9:27015", "1.171.20.9"),
    ("127.0.0.1", "127.0.0.1"),
    ("my folder is C:\\Users\\John Smith", "smith"),
    ("C:\\Users\\John Smith (2)\\x", "smith"),
    ("C:\\Users\\O'Brien\\x", "brien"),
    ("frostbyte77", "frostbyte77"),
    ("fr\u200bostbyte_77", "ostbyte"),
    ("frostbyte_77\u2019s", "frostbyte"),
    ("FROSTBYTE_77", "frostbyte"),
    ("john.smith @ gmail.com", "john.smith"),
    ("j\u00f6hn@gmail.com", "j\u00f6"),
    ("'o'hara@x.com", "hara"),
    ("paypal.me/realjohn", "realjohn"),
    ("https://steamcommunity.com%2Fid%2Frealjohn", "realjohn"),
    ("<https://steamcommunity.com/id/realjohn>", "realjohn"),
    ("[me](https://steamcommunity.com/id/realjohn)", "realjohn"),
    ("discord.gg/realjohn", "realjohn"),
    ("7656 1198 0000 00001", "1198 0000"),
    ("[2a02:c7c::1]:27015", "2a02"),
    ("\uff20frostbyte_77", "frostbyte"),
])
def test_round_3_details_are_hidden(text, secret):
    assert secret.lower() not in said3(text).lower()


def test_only_the_games_own_version_looks_like_a_version():
    assert said3("game 1.38.8.1 works") == "game 1.38.8.1 works"


def test_csgo_project_and_everyday_names_stay_readable():
    assert said3("CS:GO Project crashes in C:\\CSGO Project\\csgo") == \
        "CS:GO Project crashes in C:\\CSGO Project\\csgo"
    assert said3("the update broke it") == "the update broke it"     # a member called Update
    assert said3("Amanda") == "Player 2"     # a known name of 5 or more letters that is not an everyday word


def test_a_writer_who_left_is_hidden_in_other_tickets_too():
    msgs = transcript(7, LEFT, STAFF, DAY, ["**[17:01] gone_player9:** hi"])
    msgs += transcript(8, PLAYER, STAFF, DAY + timedelta(hours=1),
                       ["**[17:01] frostbyte_77:** gone_player9 has the same bug"])
    text, tickets, _ = X.make_export(entries_of(msgs), everyone(), bot_id=BOT, made_at=DAY)
    assert "gone_player9" not in text
    assert tickets[0]["opened_by"] == "Player 1"          # gone_player9 opened ticket 7, then left
    assert tickets[1]["messages"][0]["text"] == "Player 1 has the same bug"


def _trimmed_cut(lines, at_text):
    msgs = transcript(1, PLAYER, STAFF, DAY, lines)
    full = msgs[2].embeds[0].description
    at = full.index(at_text)
    msgs[2].embeds[0].description = full[:at].strip()
    msgs.append(embed_message(DAY, "Transcript Part 2", description=full[at:].strip()))
    return X.make_export(entries_of(msgs), everyone(), bot_id=BOT, made_at=DAY)[1][0]["messages"]


def test_discord_trimming_the_parts_does_not_glue_lines_or_words():
    messages = _trimmed_cut(["**[17:01] frostbyte_77:** hi", "**[17:02] gone_player9:** hello"], "**[17:02")
    assert [(m["from"], m["text"]) for m in messages] == [("Player 1", "hi"), ("Player 2", "hello")]
    messages = _trimmed_cut(["**[17:01] frostbyte_77:** x", "**[17:02] modmike:** please ask frostbyte_77 now"],
                            "frostbyte_77 now")
    assert messages[1]["text"] == "please ask Player 1 now"


def test_a_full_part_cut_inside_a_word_is_joined_without_a_gap():
    assert X.join_parts(["a" * 3995 + "frost", "byte here"]) == "a" * 3995 + "frostbyte here"
    assert X.join_parts(["x" * 4000, "**[17:02] bob:** hi"]) == "x" * 4000 + "\n**[17:02] bob:** hi"
    assert X.join_parts(["hi **[17:02] bob:** there"]) == "hi\n**[17:02] bob:** there"


def test_a_stopped_read_and_left_out_files_are_written_in_the_file(log_channel, monkeypatch):
    real = X.read_log

    async def short(*a, **k):
        k["max_messages"] = 5
        return await real(*a, **k)
    monkeypatch.setattr(X, "read_log", short)
    it = interaction(log_channel)
    run(X.export_command(it, None, None))
    body = it.followup.sent[0][2].fp.read().decode()
    assert "NOT COMPLETE: reading the log stopped at 50,000 messages" in body

    class Attachment:
        def __init__(self, name, size, fails=False):
            self.filename, self.size, self.fails = name, size, fails

        async def read(self):
            if self.fails:
                raise OSError("made up")
            return b"[10:00] a: b"
    msgs = [embed_message(DAY, "x", attachments=[Attachment("transcript-1.txt", 9_000_000),
                                                 Attachment("ticket-2.json", 10),
                                                 Attachment("ticket-3.txt", 10, fails=True),
                                                 Attachment("screenshot.png", 10)])]
    msgs[0].embeds = []
    _, _, summary = X.make_export(entries_of(msgs), everyone(), made_at=DAY)
    assert summary["skipped_files"] == 3


def test_the_real_reason_is_logged_when_the_reply_and_the_dm_fail(log_channel, monkeypatch):
    import botlog
    logged = []
    monkeypatch.setattr(botlog, "problem", lambda text, *a: logged.append(text))
    monkeypatch.setattr(botlog, "swallowed", lambda text, *a: logged.append(text))
    it = interaction(log_channel)
    response = types.SimpleNamespace(status=401, reason="Unauthorized", headers={})

    async def bad(*a, **k):
        raise discord.HTTPException(response, "Invalid Webhook Token")

    async def dm(*a, **k):
        raise discord.HTTPException(types.SimpleNamespace(status=413, reason="Too big"), "Request entity too large")
    it.followup.send = bad
    it.user.send = dm
    run(X.export_command(it, None, None))
    assert any("401" in line and "Invalid Webhook Token" in line for line in logged)
    assert any("413" in line and "too large" in line for line in logged)
    assert not any("DMs are closed" in line for line in logged)


@pytest.mark.parametrize("piece", ["\\", "a", "a.", "users/", "@a", "1:", "%5C", " ", "C:\\Users\\a b ", "a-", "_",
                                   "a_", "1.", "<@", "**[", "\u0130", "@ a.", "a@", "7656 "])
def test_odd_long_text_stays_fast(piece):
    import time as clock
    hider = X.Hider(cast3())
    began = clock.perf_counter()
    hider.hide((piece * 20000)[:20000])
    assert clock.perf_counter() - began < 0.5, piece


def test_members_named_after_maps_guns_or_hardware_keep_the_problem_readable():
    """22 Dec 2026 review: a member called Mirage or Nvidia must not hide what went wrong."""
    def named():
        found = everyone()
        found.update({10 ** 17 + 11: X.Person(["Mirage"]), 10 ** 17 + 12: X.Person(["Nvidia"]),
                      10 ** 17 + 13: X.Person(["dust2"]), 10 ** 17 + 14: X.Person(["Launcher"])})
        return found
    _, tickets, _ = one_ticket(["**[17:01] frostbyte_77:** stuttering on Mirage and Dust2 since the "
                                "nvidia driver, launcher says verify"], cast=named())
    text = tickets[0]["messages"][0]["text"]
    for word in ("Mirage", "Dust2", "nvidia", "launcher", "verify"):
        assert word in text, (word, text)
