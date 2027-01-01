"""Discord nickname follows the launcher name (cogs/discord_link.py,
27 Sep 2026), driven with stand-in Discord objects and a stand-in host, so
no real Discord or host is needed.

Run from the bot folder:  python -m pytest tests/test_name_sync.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import storage  # noqa: E402
from cogs import discord_link as L  # noqa: E402


class FakeGuild:
    def __init__(self, members):
        self.members = set(members)

    def get_member(self, discord_id):
        return object() if discord_id in self.members else None


class FakeBot:
    def __init__(self, guilds):
        self.guilds = guilds

    async def wait_until_ready(self):
        return None


def _setup(monkeypatch, host_name, verified=True):
    storage.data["players"].clear()
    storage.data["players"]["100"] = {
        "steam_id": "7656", "steam_name": "SteamGuy", "cs_name": "OldName",
        "steam_link_verified": verified,
    }
    monkeypatch.setattr(L, "save_data", lambda _data: None)

    async def fake_profile(steam_id):
        assert steam_id == "7656"
        return {"ok": True, "steamId": steam_id, "displayName": host_name}
    monkeypatch.setattr(L, "fetch_elo_profile", fake_profile)

    applied = []

    async def fake_apply(guild, discord_id, name):
        applied.append((discord_id, name))
        return True
    monkeypatch.setattr(L, "apply_nickname", fake_apply)
    return applied


def test_new_launcher_name_becomes_the_nickname(monkeypatch):
    applied = _setup(monkeypatch, "NewName")
    result = asyncio.run(L.sync_cs_name(FakeBot([FakeGuild({100})]), "7656"))
    assert result["renamed"] is True and result["name"] == "NewName"
    assert storage.data["players"]["100"]["cs_name"] == "NewName"
    assert applied == [(100, "NewName")]


def test_unproven_link_is_never_renamed(monkeypatch):
    applied = _setup(monkeypatch, "SomebodyElse", verified=False)
    result = asyncio.run(L.sync_cs_name(FakeBot([FakeGuild({100})]), "7656"))
    assert result["renamed"] is False and applied == []
    assert storage.data["players"]["100"]["cs_name"] == "OldName"


def test_unlinked_steam_id_does_nothing(monkeypatch):
    applied = _setup(monkeypatch, "NewName")
    result = asyncio.run(L.sync_cs_name(FakeBot([FakeGuild({100})]), "999"))
    assert result == {"linked": False, "renamed": False} and applied == []


def test_host_without_a_name_leaves_everything_alone(monkeypatch):
    applied = _setup(monkeypatch, "")
    result = asyncio.run(L.sync_cs_name(FakeBot([FakeGuild({100})]), "7656"))
    assert result["renamed"] is False and applied == []
    assert storage.data["players"]["100"]["cs_name"] == "OldName"


def test_member_not_in_server_is_stored_but_not_renamed(monkeypatch):
    applied = _setup(monkeypatch, "NewName")
    result = asyncio.run(L.sync_cs_name(FakeBot([FakeGuild(set())]), "7656"))
    assert result["renamed"] is False and applied == []
    assert storage.data["players"]["100"]["cs_name"] == "NewName"


# 24 Oct 2026: most long-standing players' Discord names had stopped following
# their launcher names. These pin the three causes down.

def test_launcher_link_from_before_the_flag_is_still_renamed(monkeypatch):
    """A launcher link made before steam_link_verified existed has no flag,
    only a discord_username. It is proven (the supporter-role rule) and must
    be renamed."""
    applied = _setup(monkeypatch, "NewName")
    player = storage.data["players"]["100"]
    del player["steam_link_verified"]
    player["discord_username"] = "someone"
    result = asyncio.run(L.sync_cs_name(FakeBot([FakeGuild({100})]), "7656"))
    assert result["renamed"] is True and applied == [(100, "NewName")]


def test_typed_link_with_no_flag_is_still_not_renamed(monkeypatch):
    """No flag and no discord_username means it was typed in, never proven."""
    applied = _setup(monkeypatch, "SomebodyElse")
    del storage.data["players"]["100"]["steam_link_verified"]
    result = asyncio.run(L.sync_cs_name(FakeBot([FakeGuild({100})]), "7656"))
    assert result["renamed"] is False and applied == []


def test_status_says_not_linked_for_a_typed_link(monkeypatch):
    """So the launcher shows Connect Discord and the player proves the link."""
    _setup(monkeypatch, "x", verified=False)
    status = L.link_status("7656")
    assert status["linked"] is False and status["reason"] == "not_proven"


def test_status_says_linked_for_a_proven_link(monkeypatch):
    _setup(monkeypatch, "x", verified=True)
    storage.data["players"]["100"]["discord_username"] = "someone"
    status = L.link_status("7656")
    assert status == {"linked": True, "discordUserId": "100", "discordUsername": "someone"}


def test_status_for_an_old_launcher_link_with_no_flag(monkeypatch):
    _setup(monkeypatch, "x")
    player = storage.data["players"]["100"]
    del player["steam_link_verified"]
    player["discord_username"] = "someone"
    assert L.link_status("7656")["linked"] is True


def test_status_for_an_unknown_steam_id():
    storage.data["players"].clear()
    assert L.link_status("999") == {"linked": False, "discordUserId": "", "discordUsername": ""}
