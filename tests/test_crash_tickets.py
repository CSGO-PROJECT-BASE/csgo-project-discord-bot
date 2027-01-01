"""22 Dec 2026. Crash tickets from the launcher (cogs/crash_tickets.py).
Made-up ids and names only: this file goes to GitHub."""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import storage  # noqa: E402
import host_api  # noqa: E402
from cogs import crash_tickets as C  # noqa: E402
from test_creators_tickets_automod import guild, run  # noqa: E402,F401 - guild is a fixture

STEAM = "76561198000000001"


class FakeHost:
    def __init__(self):
        self.calls = []
        self.answers = {}

    async def call(self, method, path, payload=None, quiet=False):
        self.calls.append((method, path, payload))
        answer = self.answers.get(path)
        if callable(answer):
            return answer(payload)
        return answer or (True, {"ok": True}, "")

    def done(self):
        return [p for m, path, p in self.calls if path == "crash/done"]


@pytest.fixture
def host(monkeypatch):
    fake = FakeHost()
    monkeypatch.setattr(host_api, "call", fake.call)
    monkeypatch.setattr(host_api, "configured", lambda: True)
    storage.data.pop(C.STORE_KEY, None)
    return fake


def request(discord_id="", **over):
    ticket = {"id": "7", "steamId": STEAM, "createdAt": 1794000000, "crashedAt": 1793999990,
              "place": "engine.dll + 0x1a2b", "code": "Access violation (0xC0000005)", "reason": "Ran out of memory",
              "launcherVersion": "2.4.7", "gameVersion": "1.38.8.1", "inMatch": True,
              "dumpPath": "C:\\Users\\%USERNAME%\\AppData\\Local\\CrashDumps\\GAME CRASH 2026-12-22 18.00.dmp",
              "logPath": "C:\\CSGO Project\\logs\\game crashes\\GAME CRASH 2026-12-22 18.00.txt",
              "signature": "engine+1a2b", "accountName": "Tester", "discordId": discord_id}
    ticket.update(over)
    return ticket


def cog(guild):
    bot = types.SimpleNamespace(get_guild=lambda i: guild, guilds=[guild])
    return C.CrashTickets(bot)


def test_linked_member_gets_a_crash_ticket_with_the_details(guild, host):
    player = guild.member("owner")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request(str(player.id))]}, "")
    assert run(cog(guild).check_once()) == 1
    channel = next(c for c in guild.channels if c.name.startswith("crash-"))
    assert player in channel.overwrites and guild.staff in channel.overwrites
    first, second = channel.sent[0], channel.sent[1]
    names = [f.name for f in first.embed.fields]
    assert "Where it crashed" in names and "Crash file on your PC" in names and "Versions" in names
    dump_field = next(f.value for f in first.embed.fields if f.name == "Crash file on your PC")
    assert "CrashDumps" in dump_field and "%USERNAME%" in dump_field
    assert "Drag **GAME CRASH 2026-12-22 18.00.dmp**" in second.content
    assert "C:\\Users\\%USERNAME%\\AppData\\Local\\CrashDumps" in second.content
    assert host.done() == [{"id": "7", "result": "posted", "guildId": str(guild.id), "channelId": str(channel.id)}]
    assert storage.data["open_tickets"][str(channel.id)]["kind"] == "crash"


def test_player_not_in_the_server(guild, host):
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request("123456789012345678")]}, "")
    assert run(cog(guild).check_once()) == 0
    assert host.done() == [{"id": "7", "result": "not_in_server", "guildId": "", "channelId": ""}]
    assert not any(c.name.startswith("crash-") for c in guild.channels)


def test_link_gone_counts_as_not_in_server(guild, host):
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request("")]}, "")
    run(cog(guild).check_once())
    assert host.done()[0]["result"] == "not_in_server"


def test_second_crash_goes_into_the_open_crash_ticket(guild, host):
    player = guild.member("owner")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request(str(player.id))]}, "")
    c = cog(guild)
    run(c.check_once())
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request(str(player.id), id="8")]}, "")
    run(c.check_once())
    crash_channels = [ch for ch in guild.channels if ch.name.startswith("crash-")]
    assert len(crash_channels) == 1
    assert any(m.embed is not None and m.embed.title == "Another game crash" for m in crash_channels[0].sent)
    assert [d["result"] for d in host.done()] == ["posted", "posted"]


def test_host_that_missed_the_answer_never_gets_a_second_ticket(guild, host):
    player = guild.member("owner")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request(str(player.id))]}, "")
    host.answers["crash/done"] = (False, {}, "Couldn't reach the host just now.")
    c = cog(guild)
    run(c.check_once())
    host.answers["crash/done"] = (True, {"ok": True}, "")
    run(c.check_once())
    assert len([ch for ch in guild.channels if ch.name.startswith("crash-")]) == 1
    first, again = host.done()
    assert first == again and first["result"] == "posted"


def test_text_from_the_launcher_cannot_ping_or_break_out(guild, host):
    player = guild.member("owner")
    bad = request(str(player.id), place="@everyone ```hi``` <@1>", dumpPath="C:\\x`\n``.dmp")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [bad]}, "")
    run(cog(guild).check_once())
    channel = next(c for c in guild.channels if c.name.startswith("crash-"))
    for field in channel.sent[0].embed.fields:
        assert "@" not in field.value
        assert field.value.count("```") in (0, 2)
    assert "@" not in channel.sent[1].content


def test_staff_channel_is_not_used_and_feed_errors_are_quiet(guild, host):
    host.answers["crash/feed"] = (False, {}, "The host doesn't know this yet.")
    c = cog(guild)
    assert run(c.check_once()) == 0
    assert c.last_problem == "The host doesn't know this yet."
    assert host.done() == []


def test_old_records_are_forgotten():
    storage.data[C.STORE_KEY] = {"handled": {"1": {"result": "posted", "at": "2026-01-01T00:00:00+00:00"},
                                             "2": {"result": "posted"}}}
    C.CrashTickets.forget_old()
    assert C.store()["handled"] == {}


# ------------------------------------------------------------
# Round 2 (22 Dec 2026, after code review)
# ------------------------------------------------------------

MDMP = "C:\\CSGO Project\\crash_csgo.exe_20261222_180000_1.mdmp"


def test_big_game_crash_file_is_never_asked_for(guild, host):
    player = guild.member("owner")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [
        request(str(player.id), dumpPath=MDMP, fileSize=178_000_000)]}, "")
    assert run(cog(guild).check_once()) == 1
    channel = next(c for c in guild.channels if c.name.startswith("crash-"))
    dump_field = next(f.value for f in channel.sent[0].embed.fields if f.name == "Crash file on your PC")
    assert ".mdmp" in dump_field and "178 MB" in dump_field
    text = channel.sent[1].content
    assert "too big for Discord (178 MB)" in text
    assert "C:\\CSGO Project" in text and "crash_csgo.exe_20261222_180000_1.mdmp" in text
    assert "keep it" in text and "Staff will ask" in text and "already in this ticket" in text
    assert "Drag **crash_csgo" not in text
    # the small text file is still asked for, from its own folder
    assert "drag **GAME CRASH 2026-12-22 18.00.txt**" in text
    assert "C:\\CSGO Project\\logs\\game crashes" in text


def test_mdmp_of_unknown_size_counts_as_too_big_and_old_launchers_still_work(guild, host):
    assert C.too_big_for_discord(request(dumpPath=MDMP)) is True
    assert C.too_big_for_discord(request(dumpPath=MDMP, fileSize=0)) is True
    assert C.too_big_for_discord(request()) is False                    # a .dmp, no size: as before
    assert C.too_big_for_discord(request(fileSize="rubbish")) is False
    assert C.too_big_for_discord(request(fileSize=9_000_000)) is False
    assert C.too_big_for_discord(request(fileSize=10_000_001)) is True
    assert "Drag **GAME CRASH 2026-12-22 18.00.dmp**" in C.send_now_text(request(fileSize=2_500_000))


def test_request_the_launcher_stopped_waiting_for_is_never_opened(guild, host):
    player = guild.member("owner")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request(str(player.id), expiresIn=10)]}, "")
    c = cog(guild)
    assert run(c.check_once()) == 0
    assert not any(ch.name.startswith("crash-") for ch in guild.channels)
    assert host.done() == [{"id": "7", "result": "failed", "guildId": "", "channelId": ""}]
    # still failed if the host sends it again
    run(c.check_once())
    assert [d["result"] for d in host.done()] == ["failed", "failed"]
    assert not any(ch.name.startswith("crash-") for ch in guild.channels)


def test_time_spent_on_earlier_requests_in_the_same_feed_counts():
    assert C.CrashTickets.too_late(request(expiresIn=60), 45) is True
    assert C.CrashTickets.too_late(request(expiresIn=60), 5) is False
    assert C.CrashTickets.too_late(request(), 10_000) is False         # an older host: no limit sent


def test_request_with_time_left_is_opened(guild, host):
    player = guild.member("owner")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request(str(player.id), expiresIn=120)]}, "")
    assert run(cog(guild).check_once()) == 1
    assert host.done()[0]["result"] == "posted"



def test_the_check_logs_only_when_the_answer_changes_and_slows_down_for_an_old_host(guild, host, monkeypatch):
    """22 Dec 2026 review: no log line on every 15 second check, and rare checks
    while the host answers "not found"."""
    logged = []
    monkeypatch.setattr(C.botlog, "event", logged.append)
    monkeypatch.setattr(C.botlog, "problem", lambda *a: logged.append(a))
    crash = cog(guild)
    host.answers["crash/feed"] = (False, {}, host_api.NOT_ON_HOST_YET)
    for _ in range(5):
        run(crash.check_once())
    assert len(logged) == 1 and crash.poll.seconds == C.CHECK_WHEN_HOST_IS_OLD
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": []}, "")
    for _ in range(5):
        run(crash.check_once())
    assert len(logged) == 2 and "answers again" in logged[1]
    assert crash.poll.seconds == C.CHECK_EVERY_SECONDS
    host.answers["crash/feed"] = (False, {}, "Couldn't reach the host just now. Try again in a minute.")
    for _ in range(5):
        run(crash.check_once())
    assert len(logged) == 3 and crash.poll.seconds == C.CHECK_EVERY_SECONDS


def test_host_api_quiet_call_writes_nothing(monkeypatch):
    import asyncio
    written = []
    monkeypatch.setattr(host_api, "configured", lambda: True)
    monkeypatch.setattr(host_api.botlog, "decision", lambda *a: written.append(a))
    monkeypatch.setattr(host_api.botlog, "swallowed", lambda *a: written.append(a))

    def broken():
        raise OSError("no route")
    monkeypatch.setattr(host_api, "_http", broken)
    assert asyncio.run(host_api.call("GET", "crash/feed", quiet=True))[0] is False
    assert written == []
    asyncio.run(host_api.call("GET", "crash/feed"))
    assert len(written) == 1


def test_a_ticket_the_host_calls_too_late_tells_the_player_once(guild, host):
    """Round 3: the host refuses "posted" after the 3 minutes. The ticket is
    open anyway, so the player is told this is the one to use."""
    player = guild.member("owner")
    host.answers["crash/feed"] = (True, {"ok": True, "tickets": [request(str(player.id))]}, "")
    host.answers["crash/done"] = (True, {"ok": True, "changed": False, "tooLate": True}, "")
    crash = cog(guild)
    assert run(crash.check_once()) == 1
    channel = next(c for c in guild.channels if c.name.startswith("crash-"))
    told = [m for m in channel.sent if "no need to open another one" in str(m)]
    assert len(told) == 1
    run(crash.check_once())   # the host hands the same request again: no second ticket, no second note
    assert len([c for c in guild.channels if c.name.startswith("crash-")]) == 1
    assert len([m for m in channel.sent if "no need to open another one" in str(m)]) == 1
