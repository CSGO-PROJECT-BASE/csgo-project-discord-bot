"""13 Oct 2026: a verification result for a player whose DMs are closed no
longer goes into the verify channel for everyone to read. It goes to a private
thread only they and staff can see, or, if the bot can't make one, behind a
button only they can use. Start verification shows it too."""
import asyncio, types

import discord
from cogs import verification as V, verify_results
import storage
from test_flow import setup, Member, Chan, Msg

P = types.SimpleNamespace
BOT = object()
SECRET = "ABCD-EFGH-JKLM"


class TrackMsg(Msg):
    def __init__(self, content="", embed=None):
        super().__init__(content, embed); self.deleted = False
    async def delete(self): self.deleted = True


class Thread:
    _n = 9000
    def __init__(self, **kw):
        Thread._n += 1; self.id = Thread._n; self.mention = f"<#{self.id}>"
        self.kw = kw; self.sent = []; self.users = []; self.deleted = False
    async def add_user(self, u): self.users.append(u)
    async def send(self, content=None, embed=None, **kw): self.sent.append((content, embed.description if embed else None))
    async def delete(self): self.deleted = True


class TChan(Chan):
    def __init__(self, i, member_sees=True, bot_threads=True):
        super().__init__(); self.id = i; self.position = i; self.member_sees = member_sees
        self.bot_threads = bot_threads; self.threads = []; self.overwrites = {}; self.can_let_in = True
    def is_news(self): return False
    def permissions_for(self, who):
        if who is BOT:
            t = self.bot_threads
            return P(view_channel=True, create_private_threads=t, send_messages_in_threads=t, manage_threads=t,
                     manage_roles=self.can_let_in)
        if getattr(who, "id", None) in self.overwrites:
            return P(view_channel=self.overwrites[who.id].get("view_channel", self.member_sees))
        return P(view_channel=self.member_sees)
    async def set_permissions(self, target, overwrite=None, reason=None, **kw):
        if not self.can_let_in:
            raise discord.Forbidden(P(status=403, reason="x"), "no")
        if overwrite is None and not kw:
            self.overwrites.pop(target.id, None)
        else:
            self.overwrites[target.id] = kw
    async def create_thread(self, **kw):
        if not self.bot_threads:
            raise discord.Forbidden(P(status=403, reason="x"), "no")
        t = Thread(**kw); self.threads.append(t); return t
    async def send(self, content=None, embed=None, view=None, **kw):
        m = TrackMsg(content or "", embed); self.sent.append((m, view)); return m


class ClosedDMs(Member):
    async def send(self, embed=None, **kw):
        raise discord.Forbidden(P(status=403, reason="Forbidden"), "Cannot send messages to this user")


class Response:
    def __init__(self): self.sent = []
    async def send_message(self, content=None, embed=None, ephemeral=False, **kw):
        self.sent.append((content, embed.description if embed else None, ephemeral))


def interaction(user, guild, message=None):
    return P(user=user, guild=guild, message=message, response=Response())


def world(verify_sees=True, bot_threads=True):
    g, _, cog = setup()
    storage.data["verification"].pop("pending_results", None)
    storage.data["verification"].pop("result_threads", None)
    storage.data["verification"].pop("result_access", None)
    storage.data["verification"]["config"]["log_channel_id"] = 12
    storage.data["verification"]["config"]["result_channel_id"] = 10
    g.chans[10] = TChan(10, member_sees=verify_sees, bot_threads=bot_threads)
    g.chans[12] = Chan()
    g.chans[20] = TChan(20, member_sees=True, bot_threads=bot_threads)
    g.text_channels = [g.chans[20], g.chans[10]]
    g.me = BOT
    m = ClosedDMs(555, g); g.members[555] = m
    return g, m, cog


def public_text(chan):
    return " ".join((msg.content or "") + " " + " ".join(e.description or "" for e in msg.embeds) for msg, _ in chan.sent)


def log_text(g):
    return " ".join(m.content for m, _ in g.chans[12].sent)


def test_closed_dms_go_to_a_private_thread_not_the_channel():
    async def run():
        g, m, cog = world()
        how = await cog.notify(m, f"You're verified. Code: `{SECRET}`", V.COLOUR["approve"])
        assert how == "thread"
        verify = g.chans[10]
        assert verify.sent == []                       # nothing posted in #verify itself
        t = verify.threads[0]
        assert t.kw["type"] == discord.ChannelType.private_thread and t.kw["invitable"] is False
        assert t.users == [m]
        assert SECRET in t.sent[0][1] and m.mention in t.sent[0][0]
        assert str(t.id) in storage.data["verification"]["result_threads"]
        assert "DMs closed" in log_text(g) and SECRET not in log_text(g)
    asyncio.run(run())


def test_verified_member_who_cannot_see_verify_is_let_in_to_verify_not_another_channel():
    """16 Dec 2026: the thread used to go in the first channel they could see,
    which was the do-not-type-here trap, and replying there kicked them."""
    async def run():
        g, m, cog = world(verify_sees=False)
        assert await cog.notify(m, "hello", V.COLOUR["approve"]) == "thread"
        verify = g.chans[10]
        assert len(verify.threads) == 1 and g.chans[20].threads == []
        ow = verify.overwrites[m.id]
        assert ow["view_channel"] is True and ow["send_messages"] is False
        tid = str(verify.threads[0].id)
        assert storage.data["verification"]["result_access"][tid]["member_id"] == m.id
        # once the thread is deleted, their access to #verify goes too
        g.get_member = lambda i: g.members.get(i)
        verify.guild = g
        cog.bot = P(get_channel=lambda i: {verify.threads[0].id: verify.threads[0], 10: verify}.get(i))
        await cog.tidy_result_posts(now=10**12)
        assert verify.threads[0].deleted and m.id not in verify.overwrites
        assert storage.data["verification"]["result_access"] == {}
    asyncio.run(run())


def test_never_makes_the_thread_anywhere_but_verify():
    async def run():
        g, m, cog = world(verify_sees=False)
        g.chans[10].can_let_in = False
        how = await cog.notify(m, "hello", V.COLOUR["approve"])
        assert how != "thread"
        assert g.chans[20].threads == []
        assert "Manage Permissions" in log_text(g)
    asyncio.run(run())


def test_never_uses_the_trap_channel_even_if_set_as_verify():
    async def run():
        g, m, cog = world()
        storage.data.setdefault("honeypot", {})["channel_id"] = 10
        try:
            how = await cog.notify(m, "hello", V.COLOUR["approve"])
            assert how != "thread" and g.chans[10].threads == [] and g.chans[20].threads == []
        finally:
            storage.data["honeypot"].pop("channel_id", None)
    asyncio.run(run())


def test_no_thread_permission_falls_back_to_a_button_only_they_can_use():
    async def run():
        g, m, cog = world(bot_threads=False)
        how = await cog.notify(m, f"Code: `{SECRET}`", V.COLOUR["approve"], kind="invite code")
        assert how == "button"
        ping, view = g.chans[10].sent[0]
        assert isinstance(view, V.ResultView)
        assert m.mention in ping.content and SECRET not in public_text(g.chans[10])
        assert "Create Private Threads" in log_text(g)
        button = next(i for i in view.children if getattr(i, "custom_id", "") == "csverify:myresult")
        # someone else pressing it sees nothing
        other = Member(777, g)
        it = interaction(other, g, ping)
        await button.callback(it)
        assert "someone else" in it.response.sent[0][0] and it.response.sent[0][1] is None
        # the player sees it, privately, and the ping goes away
        it = interaction(m, g, ping)
        await button.callback(it)
        content, text, ephemeral = it.response.sent[0]
        assert SECRET in text and ephemeral is True
        assert ping.deleted and "555" not in storage.data["verification"]["pending_results"]
    asyncio.run(run())


def test_start_verification_shows_a_waiting_result_first():
    async def run():
        g, m, cog = world()
        await cog.notify(m, "Sorry, your application wasn't accepted", V.COLOUR["deny"])
        it = interaction(m, g)
        assert await cog.show_pending_result(it) is True
        assert "wasn't accepted" in it.response.sent[0][1] and it.response.sent[0][2] is True
        assert await cog.show_pending_result(interaction(m, g)) is False
    asyncio.run(run())


def test_copy_of_something_already_on_screen_is_never_pinged():
    async def run():
        g, m, cog = world(bot_threads=False)
        assert await cog.notify(m, "copy", V.COLOUR["approve"], seen=True) == "none"
        assert g.chans[10].sent == []
        assert "saw it on screen" in log_text(g)
    asyncio.run(run())


def test_manual_deny_with_closed_dms_stays_private_and_staff_are_told():
    async def run():
        g, m, cog = world()
        storage.data["verification"]["records"]["555"] = {"steam_id": "x", "answers": {}}
        out = await cog.deny(g, "555", ["Rank requirements not met"], Member(1, g))
        assert out.startswith("Denied <@555>.") and "private thread" in out
        assert "Rank requirements" not in public_text(g.chans[10])
        assert "Rank requirements" in g.chans[10].threads[0].sent[0][1]
    asyncio.run(run())


def test_auto_approve_on_the_players_screen_does_not_promise_a_dm():
    async def run():
        g, m, cog = world()
        storage.data["verification"]["records"]["555"] = {"steam_id": "76561198000000009", "answers": {}}
        async def fake(member, r): return {"code": SECRET}
        cog.fetch_invite = fake
        text = await cog.approve(g, "555", "automatic", player_watching=True)
        assert "copy to keep" in text and "in a DM" not in text
        for _ in range(5):
            await asyncio.sleep(0)
        assert SECRET in g.chans[10].threads[0].sent[0][1]
        assert SECRET not in public_text(g.chans[10])
    asyncio.run(run())


def test_old_threads_and_pings_are_tidied_away():
    async def run():
        g, m, cog = world(bot_threads=False)
        await cog.notify(m, "old news", V.COLOUR["deny"])
        ping, _ = g.chans[10].sent[0]
        t = Thread()
        verify_results.result_threads()[str(t.id)] = 100.0
        cog.bot = P(get_channel=lambda i: {t.id: t, 10: g.chans[10]}.get(i))
        start = storage.data["verification"]["pending_results"]["555"]["at"]
        await cog.tidy_result_posts(now=start + 25 * 3600)
        assert t.deleted and storage.data["verification"]["result_threads"] == {}
        assert ping.deleted and "message_id" not in storage.data["verification"]["pending_results"]["555"]
        await cog.tidy_result_posts(now=start + 8 * 86400)
        assert "555" not in storage.data["verification"]["pending_results"]
    asyncio.run(run())
