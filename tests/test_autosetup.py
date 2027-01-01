"""Runs /cs verify autosetup and /cs verify unlock against a stand-in server,
checking the order (members get Verified BEFORE anything is hidden), that
staff-only and rules channels are left alone, and that unlock restores the
permissions exactly."""
import asyncio, itertools, os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord
from cogs import verification as V
import storage

_ids = itertools.count(100)
events = []


class Role:
    def __init__(self, name, guild=None):
        self.id = next(_ids); self.name = name; self.mention = f"@{name}"
    def __hash__(self): return self.id
    def __eq__(self, o): return getattr(o, "id", None) == self.id


class Chan:
    def __init__(self, guild, name, overwrites=None, category=None, kind="text"):
        self.guild, self.id, self.name, self.category = guild, next(_ids), name, category
        self.ow = {k.id: v for k, v in (overwrites or {}).items()}
        self.kind = kind; self.sent = []; self.mention = f"#{name}"
        self.text_channels = []
    def overwrites_for(self, t):
        o = self.ow.get(t.id); return discord.PermissionOverwrite(**dict(o)) if o else discord.PermissionOverwrite()
    async def set_permissions(self, t, overwrite=None, reason=None):
        events.append(("perm", self.name, t.name))
        if overwrite is None: self.ow.pop(t.id, None)
        else: self.ow[t.id] = overwrite
    def permissions_for(self, role):
        o = self.ow.get(role.id)
        return types.SimpleNamespace(view_channel=not (o and o.view_channel is False))
    async def send(self, content=None, embed=None, view=None, **kw):
        self.sent.append(content or ""); m = types.SimpleNamespace(id=next(_ids)); return m
    async def fetch_message(self, i): raise discord.NotFound(types.SimpleNamespace(status=404, reason=""), "")
    async def create_invite(self, **kw): return types.SimpleNamespace(url="https://discord.gg/test")


class Member:
    def __init__(self, guild, bot=False):
        self.id = next(_ids); self.bot = bot; self.roles = []; self.guild = guild; self.mention = f"<@{self.id}>"
    async def add_roles(self, r, reason=None):
        events.append(("role", self.id)); self.roles.append(r)
    async def send(self, *a, **k): pass


class Guild:
    def __init__(self):
        self.default_role = Role("@everyone")
        self.staff = Role("Staff")
        self.roles = [self.default_role, self.staff]
        self.channels = []
        self.members = [Member(self) for _ in range(5)] + [Member(self, bot=True)]
        perms = discord.Permissions(manage_roles=True, manage_channels=True, create_instant_invite=True)
        self.me = Role("bot"); self.me.guild_permissions = perms
        general_cat = self._mk("Community", kind="category")
        self.general = self._mk("general", category=general_cat)
        self.rules_channel = self._mk("rules")
        self.staffonly = self._mk("mods", {self.default_role: discord.PermissionOverwrite(view_channel=False)})
        self.voice = self._mk("Lobby", {self.default_role: discord.PermissionOverwrite(connect=True)}, kind="voice")
    def _mk(self, name, over=None, category=None, kind="text"):
        c = Chan(self, name, over, category, kind); self.channels.append(c)
        if category is not None: category.text_channels.append(c)
        return c
    @property
    def text_channels(self): return [c for c in self.channels if c.kind == "text"]
    @property
    def categories(self): return [c for c in self.channels if c.kind == "category"]
    def get_role(self, i): return next((r for r in self.roles if r.id == i), None)
    def get_channel(self, i): return next((c for c in self.channels if c.id == i), None)
    async def create_role(self, name, colour=None, reason=None):
        r = Role(name); self.roles.append(r); return r
    async def create_text_channel(self, name, position=None, topic=None, overwrites=None, reason=None, category=None):
        return self._mk(name, overwrites, category)
    async def create_category(self, name, overwrites=None, reason=None):
        return self._mk(name, overwrites, kind="category")


def test_autosetup_then_unlock():
    async def run():
        storage.data["verification"]["config"].update(
            panel_channel_id=None, review_channel_id=None, log_channel_id=None, staff_category_id=None,
            verified_role_id=None, awaiting_role_id=None, reviewer_role_id=None, panel_message_id=None,
            switched_over_at=None, public_invite=None)
        storage.data["verification"]["lock_backup"] = {}
        storage.data["config"]["staff_role_id"] = None
        g = Guild(); g.staff_id = g.staff.id
        storage.data["config"]["staff_role_id"] = g.staff.id
        admin = Member(g)
        cog = V.Verification(bot=None)
        V.asyncio.sleep = _nosleep
        events.clear()
        await cog._run_autosetup(g, admin)

        c = storage.data["verification"]["config"]
        verified = g.get_role(c["verified_role_id"])
        review = g.get_channel(c["review_channel_id"])
        assert any("Setup finished" in m for m in review.sent), review.sent
        assert c["public_invite"] == "https://discord.gg/test"
        # every human member got Verified, and every role change happened before any hiding
        assert all(verified in m.roles for m in g.members if not m.bot)
        last_role = max(i for i, e in enumerate(events) if e[0] == "role")
        first_hide = min(i for i, e in enumerate(events) if e[0] == "perm" and e[2] == "@everyone")
        assert last_role < first_hide
        # public channels hidden from everyone, visible to Verified
        for ch in (g.general, g.general.category, g.voice):
            assert ch.permissions_for(g.default_role).view_channel is False, ch.name
            assert ch.overwrites_for(verified).view_channel is True
        assert ch.overwrites_for(g.default_role).connect is True   # other settings kept
        # left alone
        assert g.rules_channel.permissions_for(g.default_role).view_channel is True
        assert not g.staffonly.overwrites_for(verified).view_channel
        verify = g.get_channel(c["panel_channel_id"])
        assert verify.permissions_for(g.default_role).view_channel is True

        # running it again changes nothing that was already done
        await cog._run_autosetup(g, admin)
        assert len([c2 for c2 in g.channels if c2.name == "verify"]) == 1

        # unlock puts everything back
        interaction = _FakeInteraction(g)
        await V.Verification.unlock.callback(cog, interaction)
        assert g.general.ow.get(g.default_role.id) is None and g.general.ow.get(verified.id) is None
        assert g.voice.overwrites_for(g.default_role).connect is True
        assert g.voice.overwrites_for(g.default_role).view_channel is None
        assert storage.data["verification"]["lock_backup"] == {}
    asyncio.run(run())


def test_preview_refuses_without_permissions():
    async def run():
        g = Guild(); g.me.guild_permissions = discord.Permissions(create_instant_invite=True)
        cog = V.Verification(bot=None)
        probs = cog._setup_problems(g)
        assert any("Manage Roles" in p for p in probs) and any("Manage Channels" in p for p in probs)
    asyncio.run(run())


_real_sleep = asyncio.sleep
async def _nosleep(*a, **k): await _real_sleep(0)


class _FakeInteraction:
    def __init__(self, g):
        self.guild = g; self.out = []
        outer = self
        class R:
            async def defer(self, **k): pass
            async def send_message(self, t, **k): outer.out.append(t)
        class F:
            async def send(self, t, **k): outer.out.append(t)
        self.response, self.followup = R(), F()


def test_always_public_channels():
    """29 Sep 2026: verify, welcome, rules, announcements and updates stay
    visible to everyone, and one an earlier run hid is shown again."""
    async def run():
        storage.data["verification"]["config"].update(
            panel_channel_id=None, review_channel_id=None, log_channel_id=None, staff_category_id=None,
            verified_role_id=None, awaiting_role_id=None, reviewer_role_id=None, panel_message_id=None,
            switched_over_at=None, public_invite=None,
            public_channel_ids=[], private_channel_ids=[])
        storage.data["verification"]["lock_backup"] = {}
        g = Guild()
        storage.data["config"]["staff_role_id"] = g.staff.id
        welcome = g._mk("welcome")
        news = g._mk("📢│announcements")
        updates = g._mk("server-updates")
        downloads = g._mk("downloads")
        # an earlier run had hidden #welcome
        welcome.ow[g.default_role.id] = discord.PermissionOverwrite(view_channel=False)
        storage.data["verification"]["lock_backup"][str(welcome.id)] = None
        cog = V.Verification(bot=None)
        V.asyncio.sleep = _nosleep
        await cog._run_autosetup(g, Member(g))
        for ch in (welcome, news, updates, g.rules_channel):
            assert ch.permissions_for(g.default_role).view_channel is True, ch.name
        assert downloads.permissions_for(g.default_role).view_channel is False
        assert str(welcome.id) not in storage.data["verification"]["lock_backup"]
        # /cs verify public can override the name rule both ways
        c = storage.data["verification"]["config"]
        c["private_channel_ids"] = [updates.id]
        assert cog._is_always_public(g, updates) is False
        c["public_channel_ids"] = [downloads.id]
        assert cog._is_always_public(g, downloads) is True
    asyncio.run(run())
