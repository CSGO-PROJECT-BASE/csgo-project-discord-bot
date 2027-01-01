"""30 Dec 2026: a banned player asks for help with signing in
(cogs/ban_on_request.py). A made-up Discord server and a made-up host: nothing
leaves this PC."""
import os
import sys
import time
import types

import discord
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import botlog  # noqa: E402
import storage  # noqa: E402
from cogs import ban_on_request as B  # noqa: E402
from cogs import feedback  # noqa: E402
from cogs import identity_resets as I  # noqa: E402
from cogs import moderation as M  # noqa: E402
from test_creators_tickets_automod import guild, run  # noqa: E402,F401
from test_unmute_unlock_giveaways import STEAM, admin, host, request, unlock_cog  # noqa: E402,F401

REASON = "Aimbot, match 4411"
OLD_WORDS = "Your launcher account is unlocked"


@pytest.fixture(autouse=True)
def fresh(guild, host):  # noqa: F811
    storage.data.pop(B.HOST_TELLS_KEY, None)
    B._shown.clear()
    host.answers["identity/reset"] = (True, {"ok": True, "name": "Kiwi", "hadToken": True}, "")
    yield
    storage.data.pop(B.HOST_TELLS_KEY, None)
    storage.data["players"].clear()


class Press:
    """One press by one person, with everything that was said kept with its settings."""

    def __init__(self, guild, user, channel, message):  # noqa: F811
        self.guild, self.user, self.channel, self.message, self.said = guild, user, channel, message, []
        self.response = types.SimpleNamespace(send_message=self._say, defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._say)

    async def _say(self, text=None, **kw):
        self.said.append((text, kw))

    async def _defer(self, **kw):
        pass


class Scene:
    def __init__(self, guild, host, monkeypatch, linked=True, **over):  # noqa: F811
        self.guild, self.host = guild, host
        self.player = guild.member("owner")
        if linked:
            storage.data["players"][str(self.player.id)] = {"steam_id": STEAM, "steam_link_verified": True}
        self.staff_channel = guild.mk("staff-notifications")
        monkeypatch.setattr(feedback, "find_staff_channel", lambda g: self.staff_channel)
        host.answers["identity/feed"] = (True, {"ok": True, "tickets": [request(**over)]}, "")
        assert run(unlock_cog(guild).check_once()) == 1
        self.channel = (next(c for c in guild.channels if c.name.startswith("unlock-")) if linked
                        else self.staff_channel)
        ((key, self.record),) = storage.data[I.STORE_KEY].items()

        async def edit(**kw):
            self.edited = kw
        self.message = types.SimpleNamespace(id=int(key), edit=edit)
        self.mod = admin(guild)

    def press(self, who=None):
        it = Press(self.guild, who or self.mod, self.channel, self.message)
        run(I.IdentityResetView().reset.callback(it))
        return it.said

    def wait(self, seconds=5):
        for key in B._shown:
            B._shown[key] -= seconds

    @property
    def resets(self):
        return len([c for c in self.host.calls if c[1] == "identity/reset"])

    def in_channels(self):
        """Everything anybody can read in any channel."""
        out = []
        for channel in self.guild.channels:
            for m in channel.sent:
                out.append(str(m.content or ""))
                if m.embed is not None:
                    out.append(str(m.embed.to_dict()))
        return "\n".join(out)


def no_pings(kw):
    allowed = kw["allowed_mentions"]
    return not (allowed.everyone or allowed.users or allowed.roles)


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("until", [0, 4000000000])
def test_banned_staff_see_it_before_their_yes(guild, host, monkeypatch, linked, until):  # noqa: F811
    logged = []
    for name in ("event", "decision", "problem", "warning", "swallowed"):
        monkeypatch.setattr(botlog, name, lambda *a, **k: logged.append(str(a)))
    s = Scene(guild, host, monkeypatch, linked, banned=True, banReason=REASON, banUntil=until)
    ((text, kw),) = s.press()
    assert "banned when they asked" in text and REASON in text and "Nothing has happened yet" in text
    assert ("No end date" in text) == (until == 0) and (f"<t:{until}:f>" in text) == (until != 0)
    assert kw["ephemeral"] is True and no_pings(kw)
    assert s.resets == 0 and not s.record.get("done")

    s.press()  # a double click
    assert s.resets == 0
    s.wait()
    ((text, kw),) = s.press()
    assert s.resets == 1 and s.record["done"]
    assert "if there is one, it stays" in text and "can sign in again" not in text and kw["ephemeral"] is True

    seen = s.in_channels()
    assert REASON not in seen and "banned" not in seen.lower() and OLD_WORDS not in seen
    assert B.CHANNEL_WORDS in s.channel.sent[-1].content
    assert REASON not in "".join(logged) and REASON not in str(s.record)
    if linked:
        (dm,) = s.player.dms
        assert "didn't lift a ban" in dm and B.APPEAL_PAGE in dm and REASON not in dm and "unlocked" not in dm
        assert "I told them about the ban" in text and "was banned when you asked" in dm
    else:
        assert s.player.dms == [] and B.APPEAL_PAGE in text


def test_every_staff_member_sees_it_for_themselves(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=True, banReason=REASON, banUntil=0)
    s.press()
    s.wait()
    assert REASON in s.press(admin(guild, "second"))[0][0] and s.resets == 0
    s.wait(B.AGAIN_WITHIN_SECONDS)  # shown too long ago: shown again
    assert REASON in s.press()[0][0] and s.resets == 0


def test_the_player_never_gets_the_line(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=True, banReason=REASON, banUntil=0)
    assert [t for t, _ in s.press(s.player)] == ["Only staff can do this."]


def test_direct_messages_closed(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=True, banReason=REASON, banUntil=0)

    async def closed(*a, **k):
        raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "Cannot send messages")
    monkeypatch.setattr(s.player, "send", closed, raising=False)
    s.press()
    s.wait()
    text = s.press()[0][0]
    assert "couldn't send them a direct message" in text and B.APPEAL_PAGE in text
    assert "banned" not in s.in_channels().lower()


def test_not_banned_goes_on_at_once(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=False)
    ((text, _kw),) = s.press()
    assert text.startswith("Done. Signing in to **Kiwi** works again. A reset never lifts a ban: if there is one")
    assert s.resets == 1 and s.player.dms == []
    # The same sentence as for a banned account, so it gives nothing away and stays true if a ban came since.
    assert s.channel.sent[-1].content == f"<@{s.player.id}> {B.CHANNEL_WORDS}"


def test_an_older_host_changes_nothing(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch)
    assert "ban" not in s.record
    ((text, _kw),) = s.press()
    assert text == "Done. **Kiwi** can sign in again." and s.resets == 1
    assert OLD_WORDS in s.channel.sent[-1].content and s.player.dms == []


@pytest.mark.parametrize("odd", [{}, {"banned": None}, {"banned": "no"}, {"banned": 0}])
def test_unknown_is_never_no(guild, host, monkeypatch, odd):  # noqa: F811
    storage.data[B.HOST_TELLS_KEY] = True  # this host has told a ban before
    s = Scene(guild, host, monkeypatch, **odd)
    text, kw = s.press()[0]
    assert "couldn't check whether" in text and kw["ephemeral"] is True and s.resets == 0
    s.wait()
    text = s.press()[0][0]
    assert s.resets == 1 and "if there is one, it stays" in text
    assert s.player.dms == [] and OLD_WORDS not in s.in_channels()


def test_the_host_is_known_by_its_first_yes_or_no(guild, host, monkeypatch):  # noqa: F811
    Scene(guild, host, monkeypatch, banned=False)
    assert storage.data[B.HOST_TELLS_KEY] is True


def test_a_ban_that_ran_out_between(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=True, banReason=REASON, banUntil=int(time.time()) - 60)
    assert "It ran out" in s.press()[0][0]


@pytest.mark.parametrize("until", [None, "soon", -5, 10 ** 30, True, 1.5])
def test_an_end_that_makes_no_sense(until):
    assert "couldn't read until when" in B.staff_line({"state": "yes", "reason": "x", "until": until, "at": 1})


def test_odd_characters_in_the_reason():
    bad = ("@everyone <@123> <@&9> <#5> <t:1:R> **big** `code` ||hid|| [here](https://bad.example)\n# title\n> quote"
           "\u202eback\u200b\x00 __u__ ~~s~~")
    shown = B.plain(bad)
    assert "@everyone" not in shown and "<" not in shown and "\n" not in shown
    for gone in ("\u202e", "\x00", " **big", " `code", " ||hid", " [here](", " __u", " ~~s"):
        assert gone not in shown, gone
    assert "big" in shown and "code" in shown and "here" in shown  # staff can still read it
    line = B.staff_line({"state": "yes", "reason": "x*" * 5000, "until": 0, "at": 1})
    assert len(line) < 1500 and "No end date" in line
    for nothing in (None, "", "\u200b"):
        assert "(none given)" in B.staff_line({"state": "yes", "reason": nothing, "until": 0, "at": 1})


def test_the_answer_of_the_reset_counts_most(guild, host, monkeypatch):  # noqa: F811
    """Not banned when they asked, banned since."""
    s = Scene(guild, host, monkeypatch, banned=False)
    host.answers["identity/reset"] = (True, {"ok": True, "name": "Kiwi", "hadToken": True, "banned": True,
                                             "banReason": REASON + " @everyone", "banUntil": 0}, "")
    ((text, kw),) = s.press()
    assert "This account is banned." in text and REASON in text and "No end date" in text
    assert "@everyone" not in text and kw["ephemeral"] is True and no_pings(kw)
    (dm,) = s.player.dms
    assert "There is a ban on this account" in dm and REASON not in dm
    assert "banned" not in s.in_channels().lower() and REASON not in str(s.record)


def test_a_ban_lifted_since_they_asked(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=True, banReason=REASON, banUntil=0)
    host.answers["identity/reset"] = (True, {"ok": True, "name": "Kiwi", "hadToken": True, "banned": False}, "")
    s.press()
    s.wait()
    text = s.press()[0][0]
    assert "No ban keeps them out" in text and s.player.dms == []


def test_a_request_from_before_with_a_new_answer(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch)
    host.answers["identity/reset"] = (True, {"ok": True, "name": "Kiwi", "banned": True, "banReason": "x"}, "")
    s.press()
    assert OLD_WORDS not in s.in_channels() and len(s.player.dms) == 1


@pytest.mark.parametrize("told, words", [
    ({}, "if there is one, it stays"),
    ({"banned": False}, "No ban keeps them out"),
    ({"banned": True, "banReason": REASON, "banUntil": 4000000000}, REASON)])
def test_the_command_says_it_too(guild, host, told, words):  # noqa: F811
    host.answers["identity/reset"] = (True, {"ok": True, "name": "Kiwi", "hadToken": True, **told}, "")
    channel = guild.mk("mods")
    it = Press(guild, admin(guild), channel, None)
    run(M.Moderation.resettoken.callback(M.Moderation(None), it, "new PC", STEAM, None))
    ((text, kw),) = it.said
    assert words in text and "unlocked" not in text and "Try again" in text
    assert kw["ephemeral"] is True and no_pings(kw) and channel.sent == []


@pytest.mark.parametrize("road", ["refuse", "command", "admin"])
def test_no_reason_is_kept_once_closed(guild, host, monkeypatch, road):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=True, banReason=REASON, banUntil=0)
    I.IdentityResets.forget_old()
    assert s.record["ban"]["reason"] == REASON  # still waiting: staff need it
    it = Press(guild, s.mod, s.channel, s.message)
    if road == "refuse":
        run(I.IdentityResetView().refuse.callback(it))
    elif road == "command":
        run(I.reset_token(STEAM, s.mod))
    else:
        s.record["done"] = "reset by the owner"  # admin_reset.py closes it itself: gone within a minute
        I.IdentityResets.forget_old()
    assert s.record["done"] and s.record["ban"] == {"state": "yes"}


def test_a_failed_reset_says_nothing_to_the_player(guild, host, monkeypatch):  # noqa: F811
    s = Scene(guild, host, monkeypatch, banned=True, banReason=REASON, banUntil=0)
    host.answers["identity/reset"] = (False, {}, "Couldn't reach the host just now.")
    before = len(s.channel.sent)
    s.press()
    s.wait()
    assert "didn't go through" in s.press()[0][0]
    assert len(s.channel.sent) == before and s.player.dms == [] and s.record["ban"]["reason"] == REASON
