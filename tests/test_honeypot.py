"""12 Oct 2026. Stand-in server tests for the trap channel for hacked
accounts (cogs/honeypot.py), plus a real discord.py load of the automod and
honeypot commands to check they build and are bound to the right cogs."""
import asyncio, itertools, os, sys, types
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord
from discord.ext import commands
import pytest

import storage
from cogs import honeypot as H
from cogs import automod as A

_ids = itertools.count(90000)


def http_error(cls, status, text):
    return cls(types.SimpleNamespace(status=status, reason=text), text)


class Role:
    def __init__(self, name, position=0):
        self.id = next(_ids); self.name = name; self.mention = f"@{name}"; self.position = position
    def __hash__(self): return self.id
    def __eq__(self, o): return getattr(o, "id", None) == self.id
    def __ge__(self, o): return self.position >= o.position
    def __gt__(self, o): return self.position > o.position


class Chan:
    def __init__(self, guild, name, overwrites=None, category=None):
        self.guild, self.id, self.name, self.category = guild, next(_ids), name, category
        self.overwrites = dict(overwrites or {}); self.sent = []; self.mention = f"<#{self.id}>"
        self.position = None
    def overwrites_for(self, target):
        o = self.overwrites.get(target)
        return discord.PermissionOverwrite(**dict(o)) if o else discord.PermissionOverwrite()
    async def set_permissions(self, target, *, overwrite=None, reason=None):
        self.overwrites[target] = overwrite
    def permissions_for(self, role):
        o = self.overwrites.get(role) or discord.PermissionOverwrite()
        return types.SimpleNamespace(view_channel=bool(o.view_channel), send_messages=bool(o.send_messages))
    async def send(self, content=None, embed=None, **kw):
        self.sent.append(types.SimpleNamespace(content=content, embed=embed))
        return types.SimpleNamespace(id=next(_ids))
    def get_partial_message(self, mid):
        async def delete(): self.sent.append(types.SimpleNamespace(content=f"deleted {mid}", embed=None))
        return types.SimpleNamespace(delete=delete)


class Thread:
    def __init__(self, parent):
        self.id = next(_ids); self.parent_id = parent.id; self.guild = parent.guild; self.name = "thread"
        self.mention = f"<#{self.id}>"


class Member:
    def __init__(self, guild, name="player", role=None):
        self.id = next(_ids); self.bot = False; self.guild = guild; self.name = name; self.display_name = name
        self.mention = f"<@{self.id}>"; self.dms = []; self.dm_closed = False
        self.guild_permissions = discord.Permissions.none()
        self.roles = [role] if role else []
        self.top_role = role or guild.default_role
        self.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    def __hash__(self): return self.id
    def __eq__(self, o): return getattr(o, "id", None) == self.id
    def __str__(self): return self.name
    async def send(self, text=None, **kw):
        if self.dm_closed:
            raise http_error(discord.Forbidden, 403, "Cannot send messages to this user")
        self.dms.append(text)


class Guild:
    def __init__(self):
        self.id = next(_ids); self.name = "CS:GO Project"; self.owner_id = 1
        self.default_role = Role("@everyone", 0); self.staff = Role("Staff", 5)
        self.verified = Role("Verified", 1); self.bot_role = Role("Bot", 10); self.high = Role("Head admin", 20)
        self.roles = [self.default_role, self.staff, self.verified, self.bot_role, self.high]
        self.channels = []; self.members = []
        self.me = Member(self, "bot", self.bot_role)
        self.me.guild_permissions = discord.Permissions(ban_members=True, manage_messages=True, manage_channels=True)
        self.bans, self.unbans = [], []
        self.refuse_ban = False; self.refuse_unban = 0
        self.log = self.mk("mod-log")
    def mk(self, name, overwrites=None, category=None):
        c = Chan(self, name, overwrites, category); self.channels.append(c); return c
    def member(self, name="player", role=None):
        m = Member(self, name, role or self.verified); self.members.append(m); return m
    def get_role(self, i): return next((r for r in self.roles if r.id == i), None)
    def get_channel(self, i): return next((c for c in self.channels if c.id == i), None)
    def get_member(self, i): return next((m for m in self.members if m.id == i), None)
    async def create_text_channel(self, name, topic=None, overwrites=None, position=None, reason=None):
        c = self.mk(name, overwrites); c.position = position; c.topic = topic; return c
    async def ban(self, user, reason=None, delete_message_seconds=None):
        if self.refuse_ban:
            raise http_error(discord.Forbidden, 403, "Missing Permissions")
        self.bans.append((user.id, delete_message_seconds, reason))
    async def unban(self, user, reason=None):
        if self.refuse_unban:
            self.refuse_unban -= 1
            raise http_error(discord.HTTPException, 500, "Internal Server Error")
        self.unbans.append(user.id)


class Message:
    def __init__(self, author, channel, content="free nitro https://scam.example"):
        self.author, self.channel, self.guild, self.content = author, channel, channel.guild, content
        self.attachments, self.mentions, self.role_mentions = [], [], []
        self.webhook_id = None; self.deleted = False
    async def delete(self): self.deleted = True


@pytest.fixture
def guild():
    d = storage.data
    g = Guild()
    d["config"].update({"staff_role_id": g.staff.id, "moderation_log_channel_id": g.log.id})
    d["verification"]["config"].update({"verified_role_id": g.verified.id,
                                        "public_invite": "https://discord.gg/example"})
    d["honeypot"] = {k: (list(v) if isinstance(v, list) else v)
                     for k, v in storage.DEFAULT_DATA["honeypot"].items()}
    return g


def make_cog(guild):
    bot = types.SimpleNamespace(guilds=[guild], get_guild=lambda i: guild if i == guild.id else None)
    return H.Honeypot(bot)


def run(coro):
    return asyncio.run(coro)


def logged_titles(guild):
    return [s.embed.title for s in guild.log.sent if s.embed is not None]


def setup_trap(guild, cog):
    run(cog.make_once())
    return guild.get_channel(storage.data["honeypot"]["channel_id"])


# ----------------------------------------------------------------- setting up

def test_channel_is_made_once_at_the_top_and_everyone_can_type(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    c = storage.data["honeypot"]
    assert trap.name == H.CHANNEL_NAME and trap.position == 0 and trap.category is None
    assert c["enabled"] and c["auto_made"] and c["action"] == "kick" and c["delete_hours"] == 1
    everyone = trap.overwrites[guild.default_role]
    assert everyone.view_channel and everyone.send_messages and everyone.create_public_threads is False
    assert trap.sent and "Don't type" in trap.sent[-1].embed.title
    assert "Trap Channel Made" in logged_titles(guild)
    # never made again by itself, even after it is deleted on purpose
    run(cog.on_guild_channel_delete(trap)); guild.channels.remove(trap)
    assert not storage.data["honeypot"]["enabled"]
    run(cog.make_once())
    assert not any(ch.name == H.CHANNEL_NAME for ch in guild.channels)


# ----------------------------------------------------------------- catching

def test_hacked_account_is_kicked_with_messages_deleted_and_told_why(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    m = guild.member("hacked")
    msg = Message(m, trap)
    run(cog.on_message(msg))
    assert msg.deleted
    assert guild.bans == [(m.id, 3600, guild.bans[0][2])]
    assert guild.unbans == [m.id]                           # kick = ban then unban
    assert m.dms and "hacked" in m.dms[0] and "https://discord.gg/example" in m.dms[0]
    assert "Hacked Account Caught" in logged_titles(guild)
    c = storage.data["honeypot"]
    assert c["caught_total"] == 1 and c["recent"][-1]["result"] == "kicked"


def test_burst_of_messages_removes_them_once(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    m = guild.member("hacked")
    msgs = [Message(m, trap) for _ in range(5)]
    async def burst():
        await asyncio.gather(*(cog.on_message(x) for x in msgs))
    run(burst())
    assert all(x.deleted for x in msgs)
    assert len(guild.bans) == 1 and storage.data["honeypot"]["caught_total"] == 1


def test_ban_mode_keeps_them_banned_and_deletes_more(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    storage.data["honeypot"].update({"action": "ban", "delete_hours": 24})
    m = guild.member("hacked")
    run(cog.on_message(Message(m, trap)))
    assert guild.bans[0][:2] == (m.id, 86400) and guild.unbans == []
    assert "banned" in m.dms[0] and "last day" in m.dms[0]


def test_staff_and_admins_are_never_removed(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    staff = guild.member("mod", guild.staff)
    admin = guild.member("admin"); admin.guild_permissions = discord.Permissions(administrator=True)
    for who in (staff, admin):
        msg = Message(who, trap, "testing")
        run(cog.on_message(msg))
        assert msg.deleted
    assert guild.bans == [] and logged_titles(guild).count("Trap Channel: Message Deleted") == 2


def test_member_above_the_bot_is_reported_not_removed(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    m = guild.member("big", guild.high)
    run(cog.on_message(Message(m, trap)))
    assert guild.bans == [] and "Trap Channel: Could Not Remove" in logged_titles(guild)
    assert storage.data["honeypot"]["caught_total"] == 0


def test_ban_refused_is_reported(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    guild.refuse_ban = True
    m = guild.member("hacked")
    run(cog.on_message(Message(m, trap)))
    assert "Trap Channel: Could Not Remove" in logged_titles(guild)
    assert storage.data["honeypot"]["recent"][-1]["result"].startswith("NOT removed")


def test_closed_dms_do_not_stop_the_kick(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    m = guild.member("hacked"); m.dm_closed = True
    run(cog.on_message(Message(m, trap)))
    assert guild.bans and guild.unbans == [m.id]


def test_unban_that_fails_is_tried_again(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    guild.refuse_unban = 1
    m = guild.member("hacked")
    run(cog.on_message(Message(m, trap)))
    assert guild.unbans == [] and storage.data["honeypot"]["pending_unbans"]
    run(cog.retry_due_unbans())
    assert guild.unbans == [m.id] and storage.data["honeypot"]["pending_unbans"] == []


def test_unban_gives_up_and_tells_staff(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    guild.refuse_unban = 100
    run(cog.on_message(Message(guild.member("hacked"), trap)))
    for _ in range(H.UNBAN_TRIES):
        run(cog.retry_due_unbans())
    assert storage.data["honeypot"]["pending_unbans"] == []
    assert "Trap Channel: Ban Could Not Be Lifted" in logged_titles(guild)


def test_other_channels_bots_and_turned_off_trap_are_ignored(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    general = guild.mk("general")
    m = guild.member()
    run(cog.on_message(Message(m, general)))
    robot = guild.member("robot"); robot.bot = True
    run(cog.on_message(Message(robot, trap)))
    storage.data["honeypot"]["enabled"] = False
    run(cog.on_message(Message(guild.member("late"), trap)))
    assert guild.bans == []


def test_thread_inside_the_trap_counts(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    m = guild.member("hacked")
    run(cog.on_message(Message(m, Thread(trap))))
    assert guild.bans and guild.bans[0][0] == m.id


def test_old_verification_result_thread_in_the_trap_is_left_alone(guild):
    """16 Dec 2026: result threads for closed DMs used to land in the trap and
    kicked the player when they replied. Those threads are ignored now."""
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    t = Thread(trap)
    storage.data.setdefault("verification", {}).setdefault("result_threads", {})[str(t.id)] = 9e18
    try:
        run(cog.on_message(Message(guild.member("real player"), t)))
        assert guild.bans == []
    finally:
        storage.data["verification"]["result_threads"].pop(str(t.id), None)


def test_automod_leaves_the_trap_channel_alone(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    storage.data["automod"].update({"enabled": True, "banned_words": ["nitro"]})
    bot = types.SimpleNamespace(get_guild=lambda i: guild, guilds=[guild], http=None)
    am = A.AutoMod(bot)
    original = A.discord.Member
    A.discord.Member = Member
    try:
        msg = Message(guild.member(), trap)
        run(am.on_message(msg))
        assert not msg.deleted   # left for the trap to deal with
        other = Message(guild.member(), guild.mk("general"))
        run(am.on_message(other))
        assert other.deleted     # the word filter still works everywhere else
    finally:
        A.discord.Member = original
        storage.data["automod"].update({"enabled": False, "banned_words": []})


# ----------------------------------------------------------------- commands

class Followup:
    def __init__(self): self.sent = []
    async def send(self, text=None, **kw): self.sent.append(text)


class Response:
    def __init__(self, followup): self.followup = followup
    async def defer(self, **kw): pass
    async def send_message(self, text=None, **kw): self.followup.sent.append(text)


class Interaction:
    def __init__(self, guild, user):
        self.guild, self.user = guild, user
        self.followup = Followup(); self.response = Response(self.followup)


def test_setup_command_makes_changes_and_turns_off(guild):
    cog = make_cog(guild)
    admin = guild.member("admin"); admin.guild_permissions = discord.Permissions(administrator=True)
    i = Interaction(guild, admin)
    run(H.Honeypot.honeypot.callback(cog, i, True,
                                     H.app_commands.Choice(name="Ban", value="ban"), 6, None))
    c = storage.data["honeypot"]
    trap = guild.get_channel(c["channel_id"])
    assert c["enabled"] and c["action"] == "ban" and c["delete_hours"] == 6 and trap.position == 0
    assert "banned" in i.followup.sent[-1] and "6 hours" in i.followup.sent[-1]
    # status
    i2 = Interaction(guild, admin)
    run(H.Honeypot.honeypotstatus.callback(cog, i2))
    assert "on" in i2.followup.sent[-1] and trap.mention in i2.followup.sent[-1]
    # turn off
    i3 = Interaction(guild, admin)
    run(H.Honeypot.honeypot.callback(cog, i3, False, None, None, None))
    assert not c["enabled"] and "off" in i3.followup.sent[-1]
    # use an existing channel: everyone gets to type in it
    own = guild.mk("general-2", category=Chan(guild, "Chat"))
    i4 = Interaction(guild, admin)
    run(H.Honeypot.honeypot.callback(cog, i4, True, None, None, own))
    assert c["channel_id"] == own.id and own.overwrites[guild.default_role].send_messages
    assert "category" in i4.followup.sent[-1]


def test_commands_build_and_are_bound_to_their_own_cogs():
    async def go():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        from shared import cs
        await A.setup_cog(bot)
        await H.setup_cog(bot)
        payload = cs.to_dict(bot.tree)
        automod = next(o for o in payload["options"] if o["name"] == "automod")
        names = {o["name"] for o in automod["options"]}
        assert {"honeypot", "honeypotstatus", "toggle", "spam"} <= names
        assert len(automod["options"]) <= 25
        for o in automod["options"]:
            assert len(o["description"]) <= 100, o["name"]
            for p in o.get("options", []):
                assert len(p["description"]) <= 100, (o["name"], p["name"])
        for command in A.automod_group.walk_commands():
            owner = command.callback.__qualname__.split(".")[0]
            # 5 Dec 2026: other parts (auto translate) keep commands in this
            # group too; only the two cogs set up here are checked here.
            if owner in ("AutoMod", "Honeypot"):
                assert type(command.binding).__name__ == owner, command.name
        await bot.close()
    asyncio.run(go())


def test_status_warns_when_the_bot_role_is_below_verified(guild):
    cog = make_cog(guild)
    trap = setup_trap(guild, cog)
    assert not any("Verified" in p for p in H.setup_problems(guild, trap))
    guild.me.top_role = guild.default_role
    assert any("Verified" in p for p in H.setup_problems(guild, trap))
