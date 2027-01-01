"""10 Nov 2026: Discord nicknames only follow PROVEN Steam links
(cogs/profiles.py), and the /cs link command (typing in a Steam id) was
removed the same day because the launcher's Connect Discord button makes the
link now. Typed links stored before then must still be read safely and never
rename anybody. Driven with stand-in Discord objects, no real Discord or Steam."""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import storage  # noqa: E402
from cogs import profiles as P  # noqa: E402
from shared import cs  # noqa: E402


class FakeBot:
    def __init__(self):
        self.guilds = [types.SimpleNamespace(id=1)]


def _setup(monkeypatch):
    storage.data["players"].clear()
    # Proven through the launcher (Connect Discord).
    storage.data["players"]["100"] = {"steam_id": "765001", "steam_name": "Old", "cs_name": "RealName",
                                      "steam_link_verified": True}
    # Launcher link from before the proven mark existed: still proven.
    storage.data["players"]["200"] = {"steam_id": "765002", "steam_name": "Old2", "cs_name": None,
                                      "discord_username": "two"}
    # An old typed link with SOMEBODY ELSE's Steam id: never renamed.
    storage.data["players"]["300"] = {"steam_id": "765001", "steam_name": "Old", "cs_name": None,
                                      "steam_link_verified": False}
    # A very old record with no flag and no cs_name key at all.
    storage.data["players"]["500"] = {"steam_id": "765005", "steam_name": "Ancient"}
    monkeypatch.setattr(P, "save_data", lambda _data: None)

    async def fake_names(ids):
        return {"765001": "FamousPlayer", "765002": "Second", "765005": "Ancient2"}
    monkeypatch.setattr(P, "fetch_steam_names", fake_names)

    applied = []

    async def fake_apply(guild, discord_id, name):
        applied.append((discord_id, name))
        return True
    monkeypatch.setattr(P, "apply_nickname", fake_apply)
    return applied


def test_name_loop_only_renames_proven_links(monkeypatch):
    applied = _setup(monkeypatch)
    cog = P.Profiles(FakeBot())
    asyncio.run(cog._sync_steam_names_once())
    renamed = dict(applied)
    assert renamed == {100: "RealName", 200: "Second"}, applied
    assert 300 not in renamed and 500 not in renamed
    # The old typed records' stored Steam names are still kept up to date.
    assert storage.data["players"]["300"]["steam_name"] == "FamousPlayer"
    assert storage.data["players"]["500"]["steam_name"] == "Ancient2"


def test_cs_link_command_is_gone():
    names = {c.qualified_name for c in cs.walk_commands()}
    assert "cs link" not in names
    assert not hasattr(P.Profiles, "link")
    assert not hasattr(P, "CONNECT_DISCORD_HINT")


class FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append((args, kwargs))


class FakeResponse:
    def __init__(self):
        self.messages = []

    async def defer(self, *args, **kwargs):
        return None

    async def send_message(self, text, ephemeral=False):
        self.messages.append(text)


def test_profile_of_an_old_typed_link_works_and_never_renames(monkeypatch):
    applied = _setup(monkeypatch)

    async def fake_profile(steam_id):
        return {"ok": True, "steamId": steam_id, "ratingVisible": False,
                "placementMatchesPlayed": 1, "placementMatchesRequired": 10}

    async def fake_playstyle(steam_id):
        return None
    monkeypatch.setattr(P, "fetch_elo_profile", fake_profile)
    monkeypatch.setattr(P, "fetch_playstyle_stats", fake_playstyle)
    monkeypatch.setattr(P, "STEAM_API_KEY", "k")
    member = types.SimpleNamespace(id=300, display_name="typed", mention="<@300>",
                                   display_avatar=types.SimpleNamespace(url="https://x/a.png"))
    interaction = types.SimpleNamespace(user=member, guild=object(), response=FakeResponse(),
                                        followup=FakeFollowup())
    asyncio.run(P.Profiles.profile.callback(P.Profiles(FakeBot()), interaction, member))
    assert applied == []
    assert interaction.followup.sent and "embed" in interaction.followup.sent[-1][1]


def test_profile_without_a_link_points_to_the_launcher(monkeypatch):
    _setup(monkeypatch)
    storage.data["players"].pop("600", None)
    member = types.SimpleNamespace(id=600, display_name="new", mention="<@600>")
    interaction = types.SimpleNamespace(user=member, guild=object(), response=FakeResponse(),
                                        followup=FakeFollowup())
    asyncio.run(P.Profiles.profile.callback(P.Profiles(FakeBot()), interaction, None))
    text = interaction.response.messages[-1]
    assert "Connect Discord" in text and "/cs link" not in text
